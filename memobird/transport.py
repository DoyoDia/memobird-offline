"""
传输后端

打印机的协议就是一条字节流，底下用什么管子送并不重要。目前有两种：

* **RFCOMM**（Linux）—— 直接用 `socket.AF_BLUETOOTH` 连打印机的 SPP 服务。
  不需要额外依赖，也不需要先在系统里配对。

* **串口**（Windows / macOS，Linux 上也能用）—— 系统把已配对的 SPP 设备映射成
  一个虚拟串口（Windows 上是 `COM3` 之类，macOS 上是 `/dev/tty.XXX`），
  用 pyserial 打开即可。需要 `pip install pyserial`。

Windows 的 CPython 没有 `AF_BLUETOOTH`/`BTPROTO_RFCOMM`，所以那边只能走串口：
在「设置 → 蓝牙和其他设备」里配对打印机，Windows 会自动分配一个"传出"COM 口。
"""

import select
import socket
import sys
import time

try:
    import serial
    import serial.tools.list_ports
    HAVE_PYSERIAL = True
except ImportError:  # pragma: no cover
    HAVE_PYSERIAL = False

HAVE_RFCOMM = hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")


class TransportError(Exception):
    pass


class Transport:
    """字节管道的最小接口。"""

    #: 给用户看的描述，例如 "RFCOMM AA:BB:… 通道 1" 或 "串口 COM3"
    description = "?"

    def send(self, data: bytes) -> None:
        raise NotImplementedError

    def recv(self, timeout: float = 0.3) -> bytes:
        """读一批数据；超时没数据就返回 b""。连接断开时抛 TransportError。"""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @property
    def is_open(self) -> bool:
        raise NotImplementedError


# --------------------------------------------------------------- RFCOMM

class RfcommTransport(Transport):
    """Linux 上直连蓝牙 SPP。"""

    def __init__(self, sock, address: str, channel: int):
        self._sock = sock
        self.description = f"RFCOMM {address} 通道 {channel}"

    def send(self, data: bytes) -> None:
        if self._sock is None:
            raise TransportError("连接已关闭")
        self._sock.sendall(data)

    def recv(self, timeout: float = 0.3) -> bytes:
        sock = self._sock
        if sock is None:
            raise TransportError("连接已关闭")
        try:
            ready, _, _ = select.select([sock], [], [], timeout)
            if not ready:
                return b""
            data = sock.recv(4096)
        except (socket.timeout, ValueError):
            return b""
        except OSError as exc:
            raise TransportError(str(exc)) from exc
        if not data:
            raise TransportError("对端关闭了连接")
        return data

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    @property
    def is_open(self) -> bool:
        return self._sock is not None


# ---------------------------------------------------------------- 串口

class SerialTransport(Transport):
    """通过虚拟串口连蓝牙 SPP（Windows 的唯一可行路径）。"""

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 30.0):
        if not HAVE_PYSERIAL:
            raise TransportError("需要 pyserial：pip install pyserial")
        try:
            self._serial = serial.Serial(port=port, baudrate=baudrate,
                                         timeout=0.3, write_timeout=timeout)
        except Exception as exc:
            raise TransportError(f"打开串口 {port} 失败：{exc}") from exc
        self.description = f"串口 {port}"

    def send(self, data: bytes) -> None:
        if self._serial is None:
            raise TransportError("连接已关闭")
        try:
            self._serial.write(data)
            self._serial.flush()
        except Exception as exc:
            raise TransportError(str(exc)) from exc

    def recv(self, timeout: float = 0.3) -> bytes:
        if self._serial is None:
            raise TransportError("连接已关闭")
        try:
            waiting = self._serial.in_waiting
            if waiting:
                return self._serial.read(waiting)
            # 阻塞到 pyserial 自己的 timeout（0.3s）为止，读到一个字节就返回
            first = self._serial.read(1)
            if not first:
                return b""
            extra = self._serial.in_waiting
            return first + (self._serial.read(extra) if extra else b"")
        except Exception as exc:
            raise TransportError(str(exc)) from exc

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None

    @property
    def is_open(self) -> bool:
        return self._serial is not None


# ------------------------------------------------------------ 设备发现

def looks_like_serial_port(target: str) -> bool:
    """判断一个目标字符串是串口名还是蓝牙地址。"""
    t = target.strip()
    if t.upper().startswith("COM"):
        return True
    return t.startswith("/dev/")


def list_serial_ports() -> list:
    """
    列出串口，返回 [(端口名, 描述), ...]。

    Windows 上把打印机配对后会出现两个 COM 口（传入/传出），要用**传出**那个。
    两个都试一下最省事：传入的那个打开会直接失败。
    """
    if not HAVE_PYSERIAL:
        return []
    ports = []
    for info in serial.tools.list_ports.comports():
        label = info.description or ""
        if info.manufacturer and info.manufacturer not in label:
            label = f"{label} ({info.manufacturer})".strip()
        ports.append((info.device, label or info.device))
    return ports


def default_backend() -> str:
    """当前平台该用哪个后端。"""
    return "rfcomm" if (sys.platform.startswith("linux") and HAVE_RFCOMM) else "serial"


def rfcomm_unavailable_reason() -> str:
    """
    解释为什么用不了 RFCOMM，尽量给出可操作的建议。

    最容易踩的一个坑：**Anaconda 发行的 CPython 编译时没带蓝牙支持**，
    `socket.AF_BLUETOOTH` 直接不存在，而同一台机器上的系统 python3 是好的。
    报错时如果不点破这一点，很容易被误判成"没有蓝牙适配器"。
    """
    if HAVE_RFCOMM:
        return ""
    if not sys.platform.startswith("linux"):
        return ("当前系统不是 Linux，Python 没有 AF_BLUETOOTH。\n"
                "请先在系统里配对打印机，然后用串口名连接（Windows 上形如 COM3）。")

    hint = ("这个 Python 编译时没有带蓝牙支持（socket.AF_BLUETOOTH 不存在），"
            "不是缺适配器。")
    if "conda" in sys.prefix.lower() or "anaconda" in sys.executable.lower():
        hint += ("\n检测到你在用 Anaconda 的 Python —— 它的 CPython 就是不带蓝牙的。"
                 "\n改用系统自带的解释器即可，例如：/usr/bin/python3 mbprint.py …")
    else:
        hint += "\n换一个系统自带的 python3 试试。"
    return hint
