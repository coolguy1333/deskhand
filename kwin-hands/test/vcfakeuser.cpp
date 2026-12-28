// TEST ONLY (nested KWin): plays THE USER'S mouse and keyboard, as if from real devices. Never install this.
#include <config-kwin.h>
#include "input.h"
#include "keyboard_input.h"
#include "plugin.h"
#include "pointer_input.h"
#include "wayland/seat.h"
#include "wayland_server.h"
#include <QDBusConnection>
using namespace KWin;
static std::chrono::microseconds now() { return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()); }
class User : public Plugin
{
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.deskhand.User")
public:
    User() { QDBusConnection::sessionBus().registerObject(QStringLiteral("/VcUser"), this, QDBusConnection::ExportScriptableSlots); }
public Q_SLOTS:
    Q_SCRIPTABLE void Plug() { waylandServer()->seat()->setHasPointer(true); waylandServer()->seat()->setHasKeyboard(true); }
    Q_SCRIPTABLE void Move(double x, double y) { input()->pointer()->processMotionAbsolute(QPointF(x, y), now()); input()->pointer()->processFrame(); }
    Q_SCRIPTABLE void Button(int b, bool down) { input()->pointer()->processButton(b, down ? PointerButtonState::Pressed : PointerButtonState::Released, now()); input()->pointer()->processFrame(); }
    Q_SCRIPTABLE void Key(int c, bool down) { input()->keyboard()->processKey(c, down ? KeyboardKeyState::Pressed : KeyboardKeyState::Released, now()); }
    Q_SCRIPTABLE QString Pos() { const auto p = input()->pointer()->pos(); return QStringLiteral("%1,%2").arg(p.x()).arg(p.y()); }
};
class UserFactory : public PluginFactory
{
    Q_OBJECT
    Q_PLUGIN_METADATA(IID PluginFactory_iid FILE "vcfakeuser.json")
    Q_INTERFACES(KWin::PluginFactory)
public:
    std::unique_ptr<Plugin> create() const override { return std::make_unique<User>(); }
};
#include "vcfakeuser.moc"
