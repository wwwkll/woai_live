"""按项目隔离的本用户本机窗口激活通道，不执行外部命令。"""
import hashlib
from pathlib import Path


def server_name(root):
    identity = str(Path(root).resolve()).casefold().encode('utf-8')
    return 'woai-workbench-' + hashlib.sha256(identity).hexdigest()[:24]


def activate_existing(root, timeout=250):
    from PySide6.QtNetwork import QLocalSocket
    connection = QLocalSocket()
    try:
        connection.connectToServer(server_name(root))
        if not connection.waitForConnected(timeout):
            return False
        connection.write(b'activate\n')
        connection.waitForBytesWritten(timeout)
        if not connection.bytesAvailable() and not connection.waitForReadyRead(timeout):
            return False
        return bytes(connection.readAll()) == b'ok\n'
    finally:
        connection.abort()


def serve_activation(root, window, parent):
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtCore import Qt
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.UserAccessOption)
    name = server_name(root)
    if not server.listen(name):
        # 调用方已持有PlayerOwner；只清理本项目残留名称。
        QLocalServer.removeServer(name)
        if not server.listen(name):
            raise RuntimeError('工作台窗口激活通道无法建立')

    def accept():
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            received = bytearray()
            def read(socket=socket, received=received):
                received.extend(bytes(socket.readAll()))
                if len(received) > 32:
                    socket.abort()
                elif b'\n' in received:
                    if bytes(received) == b'activate\n':
                        if window.windowState() & Qt.WindowMinimized:
                            window.showNormal()
                        else:
                            window.show()
                        window.raise_()
                        window.requestActivate()
                        socket.write(b'ok\n')
                        socket.flush()
                    socket.disconnectFromServer()
            socket.readyRead.connect(read)
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable():
                read()
    server.newConnection.connect(accept)
    return server
