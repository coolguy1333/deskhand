// vc-window-mirror: one hidden see-through window, "Windows for OBS", with 4 slots of 1280x720 (2 x 2). Each slot
// shows a live copy of one window (by KWin's window id) or one screen, the way Plasma draws its taskbar thumbnails. OBS
// captures only THIS window, so the user picks once, ever; and a window that closes just leaves its corner empty.
// Driven by vc/obs_windows.py over a private socket ($XDG_RUNTIME_DIR/vc-window-mirror.sock), one JSON line each way:
//   {"slots": [{"uuid": "{..}", "output": "", "mark": "", "h": "left", "v": "top", "crop": [l, t, r, b]}, ...]}  (all 4)
//   {}                                    just the state     {"quit": true}
//   -> {"slots": [{"uuid", "w", "h", "ready"}, ...]}
#include <QFile>
#include <QGuiApplication>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocalServer>
#include <QLocalSocket>
#include <QQmlApplicationEngine>
#include <QQuickWindow>
#include <QSurfaceFormat>

int main(int argc, char **argv)
{
    QSurfaceFormat f = QSurfaceFormat::defaultFormat();
    f.setAlphaBufferSize(8);
    QSurfaceFormat::setDefaultFormat(f);
    QGuiApplication app(argc, argv);
    app.setApplicationName("vc-window-mirror");
    app.setDesktopFileName("vc-window-mirror");

    const QString path = qEnvironmentVariable("XDG_RUNTIME_DIR") + "/vc-window-mirror.sock";
    QLocalSocket probe;
    probe.connectToServer(path);
    if (probe.waitForConnected(300))
        return 0; // one is running already
    QLocalServer::removeServer(path);

    QQmlApplicationEngine engine;
    engine.load(QUrl("qrc:/mirror.qml"));
    if (engine.rootObjects().isEmpty())
        return 1;
    QObject *root = engine.rootObjects().first();

    QLocalServer server;
    server.setSocketOptions(QLocalServer::UserAccessOption);
    if (!server.listen(path))
        return 1;
    QObject::connect(&server, &QLocalServer::newConnection, &app, [&] {
        while (QLocalSocket *s = server.nextPendingConnection()) {
            QObject::connect(s, &QLocalSocket::disconnected, s, &QObject::deleteLater);
            QObject::connect(s, &QLocalSocket::readyRead, s, [s, root, &app] {
                if (!s->canReadLine())
                    return;
                const QJsonObject req = QJsonDocument::fromJson(s->readLine()).object();
                if (req.contains("slots"))
                    QMetaObject::invokeMethod(root, "apply", Q_ARG(QVariant, req["slots"].toArray().toVariantList()));
                QVariant out;
                QMetaObject::invokeMethod(root, "report", Q_RETURN_ARG(QVariant, out));
                s->write(out.toString().toUtf8() + "\n");
                s->flush();
                s->disconnectFromServer();
                if (req["quit"].toBool())
                    QMetaObject::invokeMethod(&app, "quit", Qt::QueuedConnection);
            });
        }
    });
    return app.exec();
}
