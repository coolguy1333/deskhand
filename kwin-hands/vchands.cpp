// deskhand hands: a KWin plugin that gives deskhand agents a second "hand".
//
// Wayland has one pointer and one keyboard focus. Agents used to click on the user's screens by really moving the user's pointer
// (uinput) and putting it back. This sends the click straight to the window under a point instead: the seat's pointer
// focus is lent to that window for a fraction of a second, then given back to whatever is under THE USER'S pointer. The
// pointer on the screen never moves, no window is activated or raised.
//
//   org.kde.KWin /VcHands  Act(json) -> "ok <window id>" | "err: why"
//     {"steps": [{"t":"move","x":..,"y":..}, {"t":"down","b":272}, {"t":"up","b":272}, {"t":"wheel","n":2},
//                {"t":"wait","ms":60}]}                                       (first step must be a move)
//     {"win": "<window id>", "keys": [[evdev code, 1|0], ...]}                [0, ms] = wait (X11 windows only)
//
// While lent: the user's pointer keeps moving on the screen, only the user's app does not hear of it for that moment. When THE USER
// presses a button or scrolls, the loan ends at once and the user's click goes where it belongs. Never works while the
// screen is locked, and never while the user holds a button (it waits, then answers "err: busy").
#include <config-kwin.h>

#include "core/inputdevice.h"
#include "input.h"
#include "input_event.h"
#include "input_event_spy.h"
#include "keyboard_input.h"
#include "options.h"
#include "plugin.h"
#include "pointer_input.h"
#include "wayland/display.h"
#include "wayland/seat.h"
#include "wayland/surface.h"
#include "wayland_server.h"
#include "window.h"
#include "workspace.h"
#include "x11eventfilter.h"
#include "x11window.h"
#include "main.h"
#include "xkb.h"

#include <QDBusConnection>
#include <QDBusContext>
#include <QDBusMessage>
#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPointer>
#include <QSet>
#include <QTimer>

#include <linux/input-event-codes.h>
#include <xcb/xcb.h>

using namespace KWin;

static std::chrono::microseconds now()
{
    return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch());
}

// While a window is lent, KWin must not move the seat's focus when THE USER'S pointer crosses into another window (Xwayland
// lets go of a held button on every re-enter). KWin already has that rule for as long as a button is down, so the
// loan counts as one: a made-up button in PointerInputRedirection::m_buttons (private: reached the legal way, through
// an explicit instantiation).
template<auto M>
struct Open
{
    friend auto &buttonsOf(PointerInputRedirection &p)
    {
        return p.*M;
    }
};
auto &buttonsOf(PointerInputRedirection &p);
template struct Open<&PointerInputRedirection::m_buttons>;
static constexpr uint32_t LOAN = 0x2f0;

class Hands : public Plugin, public InputEventFilter, protected QDBusContext
{
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.deskhand.Hands")

public:
    Hands()
        : InputEventFilter(InputFilterOrder::InternalWindow) // after the user's decorations, popups, shortcuts; before apps
    {
        m_timer.setSingleShot(true);
        input()->installInputEventFilter(this);
        input()->installInputEventSpy(&m_spy);
        input()->installInputEventFilter(&m_menuGuard);
        m_unguard.setSingleShot(true);
        connect(&m_unguard, &QTimer::timeout, this, [this] {
            if (!busy() && !m_backFocus.isActive()) {
                m_quiet.reset();
            }
        });
        m_backFocus.setSingleShot(true);
        connect(&m_backFocus, &QTimer::timeout, this, &Hands::returnXFocus);
        connect(workspace(), &Workspace::windowActivated, this, &Hands::activated);
        // drag and drop between Wayland programs follows the real pointer: that needs the old way
        connect(waylandServer()->seat(), &SeatInterface::dragStarted, this, [this] {
            if (m_active && m_lent) {
                QTimer::singleShot(0, this, [this] {
                    if (m_active) {
                        seat()->cancelDrag();
                        finish(QStringLiteral("err: drag and drop"));
                    }
                });
            }
        });
        connect(kwinApp(), &Application::x11ConnectionAboutToBeDestroyed, this, &Hands::x11Gone);
        connect(workspace(), &Workspace::windowAdded, this, &Hands::added);
        m_loud.setSingleShot(true);
        connect(&m_loud, &QTimer::timeout, this, &Hands::loud);
        m_keyTimer.setSingleShot(true);
        connect(&m_keyTimer, &QTimer::timeout, this, &Hands::nextKey);
        connect(&m_timer, &QTimer::timeout, this, &Hands::next);
        QDBusConnection::sessionBus().registerObject(QStringLiteral("/VcHands"), this,
                                                     QDBusConnection::ExportScriptableSlots);
    }

    ~Hands() override
    {
        loud();
        if (m_active) {
            finish(QStringLiteral("err: cut short: stopped"));
        }
        if (m_keyJob) {
            endKeyJob(QStringLiteral("err: cut short: stopped"));
        }
        QDBusConnection::sessionBus().unregisterObject(QStringLiteral("/VcHands"));
    }

    // ---- the user's own input, before KWin acts on it (spies come before all filters): whatever is lent goes back first, and
    // from here on focus changes are THE USER'S and must work as always
    void theirs()
    {
        if (m_active && m_lent) {
            finish(short_());
        }
        if (m_holding) {
            endKeyJob(QStringLiteral("err: cut short: the user clicked or switched windows"));
        }
        m_since.invalidate();
        if (m_quiet) {
            m_backFocus.stop();
            returnXFocus();
            m_quiet.reset();
        }
    }
    // The answer when a pointer job ends before its last step.
    QString short_() const
    {
        return m_pressed ? QStringLiteral("err: cut short: the user used the mouse") : QStringLiteral("err: busy");
    }

    struct Spy : InputEventSpy
    {
        Hands *h;
        explicit Spy(Hands *hands)
            : h(hands)
        {
        }
        void pointerButton(PointerButtonEvent *event) override
        {
            if (event->state == PointerButtonState::Pressed) {
                h->theirs();
            }
        }
        void pointerAxis(PointerAxisEvent *) override
        {
            if (h->m_active && h->m_lent) {
                h->finish(h->short_());
            }
        }
        void touchDown(TouchDownEvent *) override
        {
            h->theirs();
        }
        void keyboardKey(KeyboardKeyEvent *event) override
        {
            // alt+tab, super, ctrl+n: the user may be opening or switching windows (plain typing never does)
            if (event->state == KeyboardKeyState::Pressed
                && event->modifiers & (Qt::AltModifier | Qt::MetaModifier | Qt::ControlModifier)
                && !(event->key == Qt::Key_Control || event->key == Qt::Key_Shift)) {
                if (event->modifiers & (Qt::AltModifier | Qt::MetaModifier)) {
                    h->theirs();
                } else {
                    h->m_since.invalidate();
                }
            }
        }
    };

    // A menu an agent opened in a native Wayland program grabs the keyboard (KWin's popup filter sends every key there).
    // What THE USER types still belongs to the user's window. (The user's next click only closes that menu: KWin's rule for menus.)
    struct MenuGuard : InputEventFilter
    {
        Hands *h;
        explicit MenuGuard(Hands *hands)
            : InputEventFilter(InputFilterOrder::InteractiveMoveResize)
            , h(hands)
        {
        }
        bool keyboardKey(KeyboardKeyEvent *event) override
        {
            Window *theirs = workspace()->activeWindow();
            if (h->m_holding || !h->menu() || !theirs || !theirs->surface() || theirs->pid() == h->menu()->pid()) {
                return false;
            }
            if (event->state == KeyboardKeyState::Repeated) {
                return true;
            }
            SeatInterface *seat = h->seat();
            if (seat->focusedKeyboardSurface() != theirs->surface()) {
                auto held = input()->keyboard()->unfilteredKeys();
                held.removeAll(event->nativeScanCode);
                seat->setFocusedKeyboardSurface(theirs->surface(), held);
            }
            seat->setTimestamp(event->timestamp);
            seat->notifyKeyboardKey(event->nativeScanCode, event->state, waylandServer()->display()->nextSerial());
            const auto m = input()->keyboard()->xkb()->modifierState();
            seat->notifyKeyboardModifiers(m.depressed, m.latched, m.locked, input()->keyboard()->xkb()->currentLayout());
            return true;
        }
    };
    // The innermost open menu that an agent's click opened.
    Window *menu()
    {
        while (!m_menus.isEmpty()) {
            Window *w = m_menus.last();
            if (w && !w->isDeleted() && w->surface() && w->hasPopupGrab()) {
                return w;
            }
            m_menus.removeLast();
        }
        return nullptr;
    }

    // ---- the user's own input while a window is lent
    bool pointerMotion(PointerMotionEvent *) override
    {
        if (!m_lent) {
            return false;
        }
        lend();
        return true;
    }
    bool pointerFrame() override
    {
        return m_lent;
    }
    bool keyboardKey(KeyboardKeyEvent *event) override
    {
        if (m_holding && event->state != KeyboardKeyState::Repeated) {
            const auto m = input()->keyboard()->xkb()->modifierState();
            m_kept.append({event->nativeScanCode, event->state, event->timestamp, {m.depressed, m.latched, m.locked}});
        }
        return m_holding;
    }

public Q_SLOTS:
    Q_SCRIPTABLE QString Act(const QString &json)
    {
        const QJsonObject o = QJsonDocument::fromJson(json.toUtf8()).object();
        if (waylandServer()->isScreenLocked()) {
            return QStringLiteral("err: the screen is locked");
        }
        if (o.contains(QLatin1String("quiet"))) {
            return quiet(o.value(QLatin1String("quiet")).toString());
        }
        if (o.contains(QLatin1String("keys"))) {
            return keys(o);
        }
        if (busy()) {
            return QStringLiteral("err: busy");
        }
        m_steps = o.value(QLatin1String("steps")).toArray();
        if (m_steps.isEmpty() || m_steps.at(0).toObject().value(QLatin1String("t")) != QLatin1String("move")) {
            return QStringLiteral("err: the first step must be a move");
        }
        m_i = 0;
        m_active = true;
        m_pressed = false;
        m_id.clear();
        m_target.clear();
        m_age.start();
        m_reply = QDBusMessage();
        if (calledFromDBus()) {
            setDelayedReply(true);
            m_reply = message();
        }
        m_timer.start(0);
        return QString();
    }

private:
    bool busy() const
    {
        return m_active || m_keyJob;
    }
    // Xwayland is going away (it crashed, or the session ends): nothing may touch its connection any more.
    void x11Gone()
    {
        m_backFocus.stop();
        m_unguard.stop();
        m_quiet.reset();
        if (m_keyJob) {
            endKeyJob(QStringLiteral("err: cut short: X11 stopped"));
        }
    }

    SeatInterface *seat() const
    {
        return waylandServer()->seat();
    }

    // The seat's pointer focus -> the agent's window, at the agent's position.
    bool lend()
    {
        if (!m_target || m_target->isDeleted() || !m_target->surface()) {
            return false;
        }
        if (!m_lent) {
            m_lent = true;
            buttonsOf(*input()->pointer()).insert(LOAN, PointerButtonState::Pressed);
        }
        if (seat()->focusedPointerSurface() != m_target->surface()) {
            seat()->setTimestamp(now());
            seat()->notifyPointerEnter(m_target->surface(), m_pos, m_target->inputTransformation());
        }
        return true;
    }

    // ... and back to whatever is under the user's own pointer.
    void giveBack()
    {
        if (!m_lent) {
            return;
        }
        m_lent = false;
        auto &buttons = buttonsOf(*input()->pointer());
        buttons.remove(LOAN);
        auto held = std::exchange(buttons, {}); // the user may be pressing one right now: still find the window under the user
        input()->pointer()->update();
        buttons = held;
        seat()->setTimestamp(now());
        Window *theirs = input()->pointer()->focus();
        if (theirs && !theirs->isDeleted() && theirs->surface() && !input()->pointer()->decoration()) {
            const QPointF p = input()->pointer()->pos();
            if (seat()->focusedPointerSurface() != theirs->surface()) {
                seat()->notifyPointerEnter(theirs->surface(), p, theirs->inputTransformation());
            } else {
                seat()->notifyPointerMotion(p);
            }
            seat()->notifyPointerFrame();
        } else {
            seat()->notifyPointerLeave();
        }
        input()->pointer()->updatePointerConstraints(); // a game of the user's that had the pointer locked gets the lock back
    }

    // X11 programs (games under Wine too) take the focus and come to the front when they are clicked. During the loan
    // and just after it KWin does not get to hear those requests (QuietFocus), and the X focus goes back at the end.
    void guardFocus()
    {
        if (auto x = qobject_cast<X11Window *>(m_target.data()); x && !x->isActive() && kwinApp()->x11Connection()) {
            m_quiet = std::make_unique<QuietFocus>(x->window());
            m_quiet->setActive(x->window());
        }
    }
    void returnXFocus()
    {
        auto c = kwinApp()->x11Connection();
        if (!m_quiet || !c) {
            return;
        }
        if (auto x = qobject_cast<X11Window *>(workspace()->activeWindow())) {
            m_quiet->setActive(x->window());
            x->takeFocus();
        } else {
            m_quiet->setActive(XCB_WINDOW_NONE);
            workspace()->focusToNull();
        }
        xcb_flush(c);
        m_unguard.start(150); // the last focus events are still on their way
    }

    // Whatever the click opened (a dialog, another window of that program) must not take the user's focus either. KWin
    // activates a new window by itself, so it goes straight back to the window the user was in.
    void activated(Window *w)
    {
        if (!w || !m_since.isValid() || m_since.elapsed() > 1500 || w == m_his) {
            return;
        }
        if (w->internalId() != m_lastId && !(w->pid() > 0 && w->pid() == m_lastPid)) {
            return; // nothing to do with the agent
        }
        if (w->internalId() != m_lastId) {
            m_follow = w; // the agent's keys go to the dialog its click opened
        }
        if (!m_his || m_his->isDeleted() || m_his->isMinimized() || w == m_his->findModal()) {
            return;
        }
        QTimer::singleShot(0, this, [this] {
            if (m_his && !m_his->isDeleted()) {
                workspace()->activateWindow(m_his);
            }
        });
    }
    void working(Window *w) // the agent is about to act in w
    {
        if (w->isClient()) { // (a menu of an X11 program is a window too, but never the one to type into)
            if (w != m_follow) {
                m_follow.clear();
            }
            m_client = w->internalId().toString();
        } else if (w->pid() != m_lastPid) {
            m_follow.clear();
            m_client = w->internalId().toString();
        }
        m_id = m_client;
        m_his = w->isActive() ? nullptr : workspace()->activeWindow();
        m_lastId = w->internalId();
        m_lastPid = w->pid();
        m_since.start();
    }

    void finish(const QString &result)
    {
        m_timer.stop();
        if (!m_down.isEmpty()) { // never leave a button down
            if (!lend()) {
                seat()->notifyPointerLeave(); // its window is gone: nobody hears it, but the seat must not think it held
            }
            const auto down = m_down;
            for (quint32 b : down) {
                seat()->notifyPointerButton(b, PointerButtonState::Released);
            }
            seat()->notifyPointerFrame();
            m_down.clear();
        }
        giveBack();
        m_since.restart();
        if (m_quiet) {
            if (qobject_cast<X11Window *>(workspace()->activeWindow())) {
                returnXFocus(); // the user may be typing in it
            } else {
                m_backFocus.start(250); // a game gets a moment to act on the click
            }
        }
        m_active = false;
        m_target.clear();
        if (m_reply.type() == QDBusMessage::MethodCallMessage) {
            QDBusConnection::sessionBus().send(m_reply.createReply(result));
        }
        m_reply = QDBusMessage();
    }

    void next()
    {
        if (!m_active) {
            return;
        }
        if (waylandServer()->isScreenLocked()) {
            return finish(m_pressed ? QStringLiteral("err: cut short: the screen is locked") : QStringLiteral("err: the screen is locked"));
        }
        if (m_age.elapsed() > 8000) {
            return finish(m_pressed ? QStringLiteral("err: cut short: took too long") : QStringLiteral("err: busy"));
        }
        if (m_i == 0 && (input()->pointer()->areButtonsPressed() || seat()->isDrag())) { // the user is mid-click or mid-drag
            if (m_age.elapsed() > 2000) {
                return finish(QStringLiteral("err: busy"));
            }
            m_timer.start(30);
            return;
        }
        while (m_i < m_steps.size()) {
            const QJsonObject s = m_steps.at(m_i++).toObject();
            const QString t = s.value(QLatin1String("t")).toString();
            if (t == QLatin1String("wait")) {
                m_timer.start(std::clamp(s.value(QLatin1String("ms")).toInt(), 0, 1000));
                return;
            }
            if (t == QLatin1String("move")) {
                m_pos = QPointF(s.value(QLatin1String("x")).toDouble(), s.value(QLatin1String("y")).toDouble());
                if (!m_target) {
                    Window *w = input()->findToplevel(m_pos);
                    if (!w || !(w->isClient() || w->isUnmanaged()) || w->isInternal() || !w->surface()) {
                        return finish(QStringLiteral("err: no window there"));
                    }
                    if (!w->clientGeometry().contains(m_pos) && !w->isPopupWindow() && !w->isUnmanaged()) {
                        return finish(QStringLiteral("err: title bar")); // KWin's own part: the old way
                    }
                    m_target = w;
                    working(w);
                }
            }
            if (!lend()) {
                // closed by this very click (a menu item, a close button): that is a click that worked
                return finish(m_pressed ? QStringLiteral("ok ") + m_id : QStringLiteral("err: the window closed"));
            }
            seat()->setTimestamp(now());
            if (t == QLatin1String("move")) {
                seat()->notifyPointerMotion(m_pos);
            } else if (t == QLatin1String("down")) {
                if (!m_pressed) {
                    guardFocus();
                }
                const quint32 b = s.value(QLatin1String("b")).toInt(BTN_LEFT);
                m_pressed = true;
                m_down.insert(b);
                seat()->notifyPointerButton(b, PointerButtonState::Pressed);
            } else if (t == QLatin1String("up")) {
                const quint32 b = s.value(QLatin1String("b")).toInt(BTN_LEFT);
                if (m_down.remove(b)) {
                    seat()->notifyPointerButton(b, PointerButtonState::Released);
                }
            } else if (t == QLatin1String("wheel")) {
                const int n = s.value(QLatin1String("n")).toInt();
                m_pressed = true;
                seat()->notifyPointerAxis(Qt::Vertical, n * 15.0, n * 120, PointerAxisSource::Wheel);
            }
            seat()->notifyPointerFrame();
        }
        finish(QStringLiteral("ok ") + m_id);
    }

    // {"quiet": "xwayland"}: the next new window of that class (an agent's hidden desk starting) does not get the focus,
    // not even for a moment. KWin's own focus stealing prevention, up until that window is there (3 s at most).
    QString quiet(const QString &cls)
    {
        if (!m_quietCls.isEmpty()) {
            m_quietMore++; // two desks starting together
        } else {
            m_level = options->focusStealingPreventionLevel();
            options->setFocusStealingPreventionLevel(FocusStealingPreventionLevel::Extreme);
        }
        m_quietCls = cls.isEmpty() ? QStringLiteral("xwayland") : cls;
        m_loud.start(3000);
        return QStringLiteral("ok");
    }
    void added(Window *w)
    {
        if (w->isPopupWindow() && w->pid() > 0 && w->pid() == m_lastPid && m_since.isValid() && m_since.elapsed() < 1500) {
            m_menus.append(w);
        }
        if (!m_quietCls.isEmpty() && w->resourceClass().contains(m_quietCls, Qt::CaseInsensitive) && --m_quietMore < 0) {
            m_loud.start(0);
        }
    }
    void loud()
    {
        if (!m_quietCls.isEmpty()) {
            m_quietCls.clear();
            options->setFocusStealingPreventionLevel(m_level);
        }
        m_quietMore = 0;
    }

    // All of it in one go on KWin's own thread: none of the user's keys can land in between.
    QString keys(const QJsonObject &o)
    {
        if (busy()) {
            return QStringLiteral("err: busy");
        }
        const QUuid id(o.value(QLatin1String("win")).toString());
        Window *w = nullptr;
        const auto all = workspace()->windows();
        for (Window *x : all) {
            if (x->internalId() == id) {
                w = x;
            }
        }
        if (!w || w->isDeleted() || !w->surface() || !w->isClient()) {
            return QStringLiteral("err: that window is gone");
        }
        if (Window *dialog = w->findModal()) { // its open dialog has the keyboard, as it would for the user
            w = dialog;
        } else if (m_follow && !m_follow->isDeleted() && m_follow->pid() == w->pid()) {
            w = m_follow;
        }
        if (!w->surface() || !w->isClient()) {
            return QStringLiteral("err: that window is gone");
        }
        working(w);
        const QJsonArray ks = o.value(QLatin1String("keys")).toArray();
        if (qobject_cast<X11Window *>(w)) {
            return x11Keys(w, ks);
        }
        Window *m = menu();
        SurfaceInterface *to = m && m->pid() == w->pid() ? m->surface() : w->surface(); // its open menu has the keyboard
        Window *active = workspace()->activeWindow();
        SurfaceInterface *theirs = active && active->surface() ? active->surface() : seat()->focusedKeyboardSurface();
        beginKeys(to);
        for (const auto &k : ks) {
            sendKey(k.toArray());
        }
        const auto mods = input()->keyboard()->xkb()->modifierState();
        endKeys(to, theirs, input()->keyboard()->unfilteredKeys(), {mods.depressed, mods.latched, mods.locked});
        return QStringLiteral("ok ") + w->internalId().toString();
    }

    struct Mods
    {
        quint32 depressed = 0, latched = 0, locked = 0;
    };
    void sendMods(const Mods &m)
    {
        seat()->notifyKeyboardModifiers(m.depressed, m.latched, m.locked, input()->keyboard()->xkb()->currentLayout());
    }

    void beginKeys(SurfaceInterface *to)
    {
        seat()->setTimestamp(now());
        if (seat()->focusedKeyboardSurface() != to) {
            seat()->setFocusedKeyboardSurface(to);
        }
        m_dep = 0;
        m_keysDown.clear();
        sendMods({});
    }

    static quint32 modifier(int c)
    {
        switch (c) {
        case KEY_LEFTSHIFT:
        case KEY_RIGHTSHIFT:
            return 1;
        case KEY_LEFTCTRL:
        case KEY_RIGHTCTRL:
            return 4;
        case KEY_LEFTALT:
            return 8;
        case KEY_LEFTMETA:
        case KEY_RIGHTMETA:
            return 64;
        }
        return 0;
    }

    void sendKey(const QJsonArray &k)
    {
        const int c = k.at(0).toInt();
        const bool press = k.at(1).toInt();
        if (c <= 0 || c > 247 || press == m_keysDown.contains(c)) {
            return;
        }
        if (press) {
            m_keysDown.insert(c);
        } else {
            m_keysDown.remove(c);
        }
        seat()->setTimestamp(now());
        sendMods({m_dep}); // KWin tells the focused window about THE USER'S modifiers, also while the user's keys are held back
        seat()->notifyKeyboardKey(c, press ? KeyboardKeyState::Pressed : KeyboardKeyState::Released,
                                  waylandServer()->display()->nextSerial());
        if (const quint32 b = modifier(c)) {
            m_dep = press ? m_dep | b : m_dep & ~b;
            sendMods({m_dep});
        }
    }

    // from: the agent's surface (null = gone); the user's: gets the keyboard back, with the keys the user is holding.
    void endKeys(SurfaceInterface *from, SurfaceInterface *theirs, const QList<uint32_t> &held, const Mods &mods)
    {
        if (from && !m_keysDown.isEmpty()) { // never leave a key down there
            if (seat()->focusedKeyboardSurface() != from) {
                seat()->setFocusedKeyboardSurface(from);
            }
            const auto left = m_keysDown;
            for (int c : left) {
                sendKey(QJsonArray{c, 0});
            }
        }
        m_keysDown.clear();
        if (seat()->focusedKeyboardSurface() != theirs) {
            seat()->setFocusedKeyboardSurface(theirs, held);
        }
        sendMods(mods);
    }

    // ---- X11 windows: Xwayland gives keys to whatever has the X focus, so that is lent too, behind KWin's back (the user's
    // window stays the active one). Takes ~0.2 s; what the user types meanwhile is kept and goes to the user's window after it.
    QString x11Keys(Window *w, const QJsonArray &ks)
    {
        if (!calledFromDBus()) {
            return QStringLiteral("err: D-Bus only");
        }
        setDelayedReply(true);
        m_keyReply = message();
        m_keyJob = true;
        m_keyTarget = w;
        m_keyId = w->internalId().toString();
        m_keys = ks;
        m_k = -1;
        m_begun = false;
        m_age2.start();
        m_keyTimer.start(0);
        return QString();
    }

    bool keyTargetThere() const
    {
        return m_keyTarget && !m_keyTarget->isDeleted() && m_keyTarget->surface() && kwinApp()->x11Connection();
    }

    void nextKey()
    {
        if (!m_keyJob) {
            return;
        }
        if (waylandServer()->isScreenLocked()) {
            return endKeyJob(m_begun ? QStringLiteral("err: cut short: the screen is locked") : QStringLiteral("err: the screen is locked"));
        }
        if (m_k < 0) { // start: not while the user is mid-key (a key the user holds on purpose, like W in a game, does not stop it)
            if (!input()->keyboard()->unfilteredKeys().isEmpty() && m_age2.elapsed() < 1000) {
                m_keyTimer.start(20);
                return;
            }
            if (!keyTargetThere()) {
                return endKeyJob(QStringLiteral("err: that window is gone"));
            }
            m_k = 0;
            m_holding = true;
            m_heldKeys = input()->keyboard()->unfilteredKeys();
            const auto m = input()->keyboard()->xkb()->modifierState();
            m_heldMods = {m.depressed, m.latched, m.locked};
            m_wasActive = workspace()->activeWindow();
            if (!m_keyTarget->isActive()) {
                auto x = static_cast<X11Window *>(m_keyTarget.data());
                auto c = kwinApp()->x11Connection();
                m_backFocus.stop();
                m_quiet = std::make_unique<QuietFocus>(x->window());
                m_quiet->setActive(x->window()); // newer Wine believes this, not the focus events
                x->takeFocus();
                xcb_set_input_focus(c, XCB_INPUT_FOCUS_POINTER_ROOT, x->window(), XCB_CURRENT_TIME);
                xcb_flush(c);
            }
            m_keyTimer.start(60);
            return;
        }
        if (!keyTargetThere()) { // closed by these very keys (enter, escape): that worked
            return endKeyJob(m_begun ? QStringLiteral("ok ") + m_keyId : QStringLiteral("err: that window is gone"));
        }
        if (workspace()->activeWindow() != m_wasActive
            || (m_begun && seat()->focusedKeyboardSurface() != m_keyTarget->surface())) {
            return endKeyJob(m_begun ? QStringLiteral("err: cut short: another window came up") : QStringLiteral("err: busy"));
        }
        if (m_age2.elapsed() > 6000) {
            return endKeyJob(m_begun ? QStringLiteral("err: cut short: took too long") : QStringLiteral("err: busy"));
        }
        if (!m_begun) {
            m_begun = true;
            beginKeys(m_keyTarget->surface());
        }
        while (m_k < m_keys.size()) {
            const QJsonArray k = m_keys.at(m_k++).toArray();
            if (k.at(0).toInt() == 0) { // [0, ms]: wait, for games that look at the keys once a frame
                m_keyTimer.start(std::clamp(k.at(1).toInt(), 0, 500));
                return;
            }
            sendKey(k);
        }
        if (m_k == m_keys.size()) { // let Xwayland and the program take them before the focus goes back
            m_k++;
            m_keyTimer.start(60);
            return;
        }
        endKeyJob(QStringLiteral("ok ") + m_keyId);
    }

    // The one way out of a key job: everything goes back to the user, and the caller always gets an answer.
    void endKeyJob(const QString &result)
    {
        m_keyTimer.stop();
        if (m_begun) {
            Window *active = workspace()->activeWindow(); // where the keys belong now
            endKeys(keyTargetThere() ? m_keyTarget->surface() : nullptr, active ? active->surface() : nullptr, m_heldKeys,
                    m_heldMods);
            m_begun = false;
        }
        if (m_holding) {
            returnXFocus();
            m_holding = false;
            m_since.restart(); // a dialog these keys opened must not take the user's focus
        }
        const auto kept = std::exchange(m_kept, {});
        for (const auto &k : kept) {
            seat()->setTimestamp(k.time);
            seat()->notifyKeyboardKey(k.code, k.state, waylandServer()->display()->nextSerial());
            sendMods(k.mods);
        }
        m_keyJob = false;
        m_keyTarget.clear();
        QDBusConnection::sessionBus().send(m_keyReply.createReply(result));
        m_keyReply = QDBusMessage();
    }

    // What KWin does not get to hear while a window is lent: the X focus coming and going, and that window's own
    // requests to be activated or raised.
    class QuietFocus : public X11EventFilter
    {
    public:
        QuietFocus(xcb_window_t w)
            : X11EventFilter(QList<int>{XCB_FOCUS_IN, XCB_FOCUS_OUT, XCB_CLIENT_MESSAGE, XCB_CONFIGURE_REQUEST})
            , m_w(w)
        {
            auto c = kwinApp()->x11Connection(); // (asked every time: Xwayland may have been restarted)
            auto r = xcb_intern_atom_reply(c, xcb_intern_atom(c, false, 18, "_NET_ACTIVE_WINDOW"), nullptr);
            m_atom = r ? r->atom : xcb_atom_t(XCB_ATOM_NONE);
            free(r);
        }
        // what X11 programs are told is the active window
        void setActive(xcb_window_t w)
        {
            if (m_atom != XCB_ATOM_NONE) {
                xcb_change_property(kwinApp()->x11Connection(), XCB_PROP_MODE_REPLACE, kwinApp()->x11RootWindow(), m_atom,
                                    XCB_ATOM_WINDOW, 32, 1, &w);
            }
        }
        bool event(xcb_generic_event_t *e) override
        {
            switch (e->response_type & ~0x80) {
            case XCB_FOCUS_IN: // (another window's, like one the user clicks right now, is KWin's business)
                return reinterpret_cast<xcb_focus_in_event_t *>(e)->event == m_w;
            case XCB_FOCUS_OUT:
                return true;
            case XCB_CLIENT_MESSAGE: {
                auto c = reinterpret_cast<xcb_client_message_event_t *>(e);
                return c->window == m_w && c->type == m_atom;
            }
            case XCB_CONFIGURE_REQUEST: { // only "put me on top", never a resize
                auto c = reinterpret_cast<xcb_configure_request_event_t *>(e);
                return c->window == m_w && !(c->value_mask & ~(XCB_CONFIG_WINDOW_STACK_MODE | XCB_CONFIG_WINDOW_SIBLING));
            }
            }
            return false;
        }

    private:
        xcb_window_t m_w;
        xcb_atom_t m_atom;
    };

    struct Kept // a key of the user's that waits until the agent's are through
    {
        quint32 code;
        KeyboardKeyState state;
        std::chrono::microseconds time;
        Mods mods;
    };

    Spy m_spy{this};
    MenuGuard m_menuGuard{this};
    QTimer m_keyTimer;
    QElapsedTimer m_age2;
    QDBusMessage m_keyReply;
    QPointer<Window> m_keyTarget;
    QPointer<Window> m_wasActive;
    QList<uint32_t> m_heldKeys;
    Mods m_heldMods;
    QString m_keyId;
    QJsonArray m_keys;
    int m_k = 0;
    bool m_keyJob = false, m_holding = false, m_begun = false;
    quint32 m_dep = 0;
    QSet<int> m_keysDown;
    QList<Kept> m_kept;
    std::unique_ptr<QuietFocus> m_quiet;

    QTimer m_timer, m_unguard;
    QString m_client;                 // the last real window (not a menu) an agent acted in
    QList<QPointer<Window>> m_menus;  // menus with a grab that an agent's click opened, innermost last
    QTimer m_backFocus, m_loud;
    QString m_quietCls;
    int m_quietMore = 0;
    FocusStealingPreventionLevel m_level = FocusStealingPreventionLevel::Low;
    QPointer<Window> m_his, m_follow;
    QUuid m_lastId;
    pid_t m_lastPid = 0;
    QElapsedTimer m_since;
    QElapsedTimer m_age;
    QJsonArray m_steps;
    int m_i = 0;
    bool m_active = false, m_lent = false, m_pressed = false;
    QPointer<Window> m_target;
    QPointF m_pos;
    QSet<quint32> m_down;
    QString m_id;
    QDBusMessage m_reply;
};

class HandsFactory : public PluginFactory
{
    Q_OBJECT
    Q_PLUGIN_METADATA(IID PluginFactory_iid FILE "vchands.json")
    Q_INTERFACES(KWin::PluginFactory)

public:
    std::unique_ptr<Plugin> create() const override
    {
        return std::make_unique<Hands>();
    }
};

#include "vchands.moc"
