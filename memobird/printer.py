"""
经典蓝牙 RFCOMM 传输 + 高层打印接口

打印机注册的是标准 SPP 服务 (UUID 00001101-0000-1000-8000-00805F9B34FB)，
所以用 Python 自带的 socket 就能连，不需要 PyBluez。
"""

import errno
import re
import select
import socket
import subprocess
import threading
import time

from . import protocol
from .protocol import Cmd, DeviceInfo, Response

SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"

# 打印机蓝牙名里常见的关键词，用来在扫描结果里挑出打印机
NAME_HINTS = ("memobird", "gugu", "ydo", "teen", "toaster",
              "baidu translate", "xiaoyuan", "cubinote", "g4", "g5")


class PrinterError(Exception):
    pass


# --------------------------------------------------------------- 扫描

def scan(timeout: int = 10) -> list:
    """
    扫描周围的经典蓝牙设备，返回 [(地址, 名字), ...]。

    走 `hcitool scan`，需要系统里有可用的蓝牙适配器。
    """
    try:
        proc = subprocess.run(
            ["hcitool", "scan", "--length", str(max(1, timeout // 1.28))],
            capture_output=True, text=True, timeout=timeout + 15,
        )
    except FileNotFoundError:
        raise PrinterError("找不到 hcitool，请先安装 bluez：sudo apt install bluez")
    except subprocess.TimeoutExpired:
        raise PrinterError("扫描超时")

    devices = []
    for line in proc.stdout.splitlines():
        match = re.match(r"\s*([0-9A-F:]{17})\s+(.*)", line, re.I)
        if match:
            devices.append((match.group(1), match.group(2).strip()))
    return devices


def find_printers(timeout: int = 10) -> list:
    """只返回名字看着像打印机的设备。"""
    return [(addr, name) for addr, name in scan(timeout)
            if any(hint in name.lower() for hint in NAME_HINTS)]


def find_spp_channel(address: str) -> int:
    """
    用 sdptool 查 SPP 的 RFCOMM 通道号，查不到就返回 1（绝大多数机型都是 1）。

    这里必须按记录解析，不能简单地抓第一个 "Channel:"。实测咕咕机 GO PRO 会注册
    三条记录：

        SerialPort   Service Class ID List: "Serial Port" (0x1101)   Channel 1  <- 要的是这条
        Apple Inc.   Service Class ID List: UUID 128 ...deca-fade...  Channel 15
        WeChat       Service Class ID List: UUID 128 ...              Channel 8

    后两条在 *Profile* Descriptor List 里也写着 "Serial Port" (0x1101)，
    所以只有认准 *Service Class ID List* 才能挑对。另外设备忙的时候 SDP 可能
    返回残缺记录，所以解析失败一律退回到通道 1。
    """
    try:
        proc = subprocess.run(["sdptool", "browse", address],
                              capture_output=True, text=True, timeout=25)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return 1

    records = []
    current = None
    section = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()

        if stripped.startswith("Service Name:"):
            current = {"name": stripped.split(":", 1)[1].strip(),
                       "is_spp": False, "channel": None}
            records.append(current)
            section = None
            continue
        if current is None:
            continue

        # 记录内的小节标题都是顶格写的
        if not line.startswith((" ", "\t")) and stripped.endswith(":"):
            section = stripped.rstrip(":")
            continue

        if section == "Service Class ID List" and "0x1101" in stripped:
            current["is_spp"] = True

        match = re.search(r"Channel:\s*(\d+)", stripped)
        if match and current["channel"] is None:
            current["channel"] = int(match.group(1))

    for record in records:
        if record["is_spp"] and record["channel"]:
            return record["channel"]
    return 1


def adapter_available() -> bool:
    """系统里有没有可用的蓝牙适配器。"""
    try:
        proc = subprocess.run(["hcitool", "dev"], capture_output=True,
                              text=True, timeout=5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return bool(re.search(r"[0-9A-F:]{17}", proc.stdout, re.I))


# ------------------------------------------------------------- 打印机

class MemobirdPrinter:
    """
    一台咕咕机。

    用法：
        p = MemobirdPrinter("AA:BB:CC:DD:EE:FF")
        p.connect()
        print(p.handshake())
        p.print_image(Image.open("x.png"))
        p.close()

    也支持 with 语句。
    """

    def __init__(self, address: str, channel: int = None, width: int = 384,
                 packet_delay: float = 0.05, on_response=None):
        self.address = address
        self.channel = channel
        self.width = width
        self.packet_delay = packet_delay
        self.on_response = on_response

        self._sock = None
        self._buffer = b""
        self._responses = []
        self._lock = threading.Lock()
        self._reader = None
        self._running = False

    # ------------------------------------------------------ 连接管理
    DEFAULT_CHANNEL = 1

    def connect(self, timeout: float = 15.0, retries: int = 4) -> None:
        """
        连接打印机。

        故意 **先直连默认通道 1**，只有连不上才去查 SDP。原因是 sdptool 查询
        会自己建一条 L2CAP 链路，链路还没释放时紧接着连 RFCOMM 必定撞上
        EBUSY(errno 16) —— 实测退避十几秒都躲不掉。而这一系列打印机的 SPP
        固定在通道 1，先试一把几乎总能成，SDP 只当兜底。
        """
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise PrinterError("这个 Python 不支持 AF_BLUETOOTH（需要 Linux）")

        candidates = [self.channel] if self.channel else [self.DEFAULT_CHANNEL]
        tried = set()
        last_error = None

        while candidates:
            channel = candidates.pop(0)
            if channel in tried:
                continue
            tried.add(channel)

            for attempt in range(retries):
                sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                                     socket.BTPROTO_RFCOMM)
                sock.settimeout(timeout)
                try:
                    sock.connect((self.address, channel))
                except OSError as exc:
                    sock.close()
                    last_error = exc
                    # EBUSY / EAGAIN 是暂时性的，退避后重试同一个通道
                    if exc.errno in (errno.EBUSY, errno.EAGAIN) and attempt < retries - 1:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    break
                else:
                    # 这个超时同时管收和发。发 1024 字节块时 RFCOMM 缓冲写满会阻塞，
                    # 设太短会让 sendall 超时，所以放宽；读那边改用 select 轮询。
                    sock.settimeout(30.0)
                    self._sock = sock
                    self.channel = channel
                    self._start_reader()
                    return

            # 这个通道走不通，且还没查过 SDP 的话，查一次再试
            if not self.channel and len(tried) == 1:
                discovered = find_spp_channel(self.address)
                if discovered not in tried:
                    time.sleep(2.0)   # 等 SDP 的链路释放
                    candidates.append(discovered)

        raise PrinterError(
            f"连接 {self.address} 失败（试过通道 {sorted(tried)}）：{last_error}\n"
            "检查：打印机是否开机、是否被手机或别的设备占用、是否已进入休眠。"
        )

    def _start_reader(self) -> None:
        self._running = True
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def close(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self):
        # 幂等：已经连上就不要再连一次，否则会撞上自己的链路报 EBUSY
        if not self.connected:
            self.connect()
        return self

    def __exit__(self, *_):
        self.close()

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # -------------------------------------------------------- 收发
    def _read_loop(self):
        while self._running and self._sock:
            sock = self._sock
            try:
                # 用 select 轮询而不是靠 socket 超时，免得为了读而把超时调小、
                # 反过来把大块写操作也给超时掉
                ready, _, _ = select.select([sock], [], [], 0.3)
                if not ready:
                    continue
                data = sock.recv(4096)
            except (socket.timeout, ValueError):
                continue
            except OSError:
                break
            if not data:
                break
            with self._lock:
                self._buffer += data
                frames, self._buffer = protocol.parse_frames(self._buffer)
                self._responses.extend(frames)
            for f in frames:
                if self.on_response:
                    try:
                        self.on_response(f)
                    except Exception:
                        pass

    def _write(self, data: bytes) -> None:
        if not self._sock:
            raise PrinterError("还没连接")
        self._sock.sendall(data)

    def clear_responses(self) -> None:
        with self._lock:
            self._responses.clear()

    def wait_response(self, cmd: int, timeout: float = 5.0) -> Response:
        """等一帧指定命令的回包，超时返回 None。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                for i, resp in enumerate(self._responses):
                    if resp.cmd == cmd:
                        return self._responses.pop(i)
            time.sleep(0.02)
        return None

    # ---------------------------------------------------- 设备指令
    def handshake(self, timeout: float = 5.0, retries: int = 3) -> DeviceInfo:
        """
        握手并取回设备信息（固件版本、电量、浓度、自动关机时间等）。

        打印机正在走纸时会顾不上回包，所以这里重试几次。
        """
        for attempt in range(retries):
            self.clear_responses()
            self._write(protocol.cmd_handshake())
            resp = self.wait_response(Cmd.HANDSHAKE, timeout)
            if resp is not None:
                return DeviceInfo(resp.tlvs())
            if attempt < retries - 1:
                time.sleep(1.0)
        raise PrinterError(
            "握手无响应。如果刚打印过，等走纸结束再试；也确认打印机没被别的设备占用。")

    def set_density(self, value: int, verify: bool = True) -> int:
        """
        设置打印浓度，返回设备实际生效的值。不同机型范围不同，
        GO Pro 是 淡 3 / 中 5 / 深 9。

        协议里有新老两套浓度接口（标签 0x19 和 0x02）。**两套设备都会回
        `0x0E:01`「成功」，但不一定真的生效** —— 实测 GO PRO 固件 1.0 上新接口
        完全没作用，只有老接口管用。所以这里写完必须读回校验，不认那个回包，
        对不上就换另一套再试。
        """
        for tag in (protocol.Setting.PRINT_DEEP, protocol.Setting.PRINT_DEEP_NEW):
            self._write(protocol.cmd_set(tag, value))
            self.wait_response(Cmd.SET_CONFIG, 2.0)
            if not verify:
                return value
            time.sleep(0.5)
            try:
                actual = self.handshake().print_deep
            except PrinterError:
                return value
            if actual == value:
                return actual
        raise PrinterError(
            f"浓度设置未生效（想设 {value}，设备仍是 {actual}）。"
            "可能超出该机型的允许范围，参考值见 README 的机型表。")

    def set_auto_shutdown(self, minutes: int) -> None:
        self._write(protocol.cmd_set_auto_shutdown(minutes))
        self.wait_response(Cmd.SET_CONFIG, 2.0)

    def wakeup(self) -> None:
        """打印前的唤醒块。不发这个有些机型不理你。"""
        for block in protocol.wakeup_packets():
            self._write(block)
            time.sleep(0.1)

    # ---------------------------------------------------- 打印接口
    def print_image(self, image, dither: bool = True, threshold: int = 128,
                    invert: bool = False, feed: bool = True,
                    progress=None) -> None:
        """
        打印一张图片。image 是 PIL.Image，会自动缩放到打印宽度。

        progress 是可选回调 progress(已发包数, 总包数)。
        """
        from . import imaging

        prepared = imaging.prepare(image, self.width, dither=dither,
                                   threshold=threshold, invert=invert)
        payload = imaging.build_bmp(prepared)
        self._send_payload(payload, protocol.print_image_packet,
                           no_footer=not feed, progress=progress)

    def print_raw_bmp(self, bmp_bytes: bytes, feed: bool = True,
                      progress=None) -> None:
        """直接送一个已经做好的 1bpp BMP。"""
        self._send_payload(bmp_bytes, protocol.print_image_packet,
                           no_footer=not feed, progress=progress)

    def print_text_native(self, text: str, bold: bool = False,
                          underline: bool = False, feed: bool = True) -> None:
        """
        用打印机内置字体打文字（TEXT 指令，GBK 编码）。

        速度快、数据量小，但字体和排版都由固件说了算，而且只能打 GBK 里有的字。
        想要控制字体/字号请改用 print_text_as_image()。
        """
        encoded = (text + "\n").encode("gbk", errors="replace")
        total = protocol.packet_count(encoded)
        self.wakeup()
        for index, chunk in enumerate(protocol.chunks(encoded), start=1):
            self._write(protocol.print_text_packet(
                chunk, index, total, bold=bold, underline=underline,
                no_footer=not feed))
            time.sleep(self.packet_delay)

    def print_text_as_image(self, text: str, font_size: int = 24,
                            font_path: str = None, align: str = "left",
                            feed: bool = True, progress=None) -> None:
        """把文字渲染成图片再打印，字体排版完全可控。"""
        from . import imaging
        image = imaging.render_text(text, self.width, font_path=font_path,
                                    font_size=font_size, align=align)
        self.print_image(image, dither=False, feed=feed, progress=progress)

    def print_qrcode(self, content: str, feed: bool = True) -> None:
        """打二维码，内容由打印机固件自己生成图形。"""
        encoded = content.encode("utf-8")
        self.wakeup()
        self._write(protocol.print_qrcode_packet(encoded, 1, 1))
        time.sleep(self.packet_delay)

    def print_icon(self, icon_id: int) -> None:
        """打印机内置图标，编号见 GTXKey.ICON_ID。"""
        self.wakeup()
        self._write(protocol.print_icon_packet(icon_id, 1, 1))
        time.sleep(self.packet_delay)

    # ------------------------------------------------------ 内部实现
    def _send_payload(self, payload: bytes, builder, no_footer: bool = False,
                      progress=None, wait_ack: float = 10.0) -> None:
        total = protocol.packet_count(payload)
        if total == 0:
            return
        self.clear_responses()
        self.wakeup()
        for index, chunk in enumerate(protocol.chunks(payload), start=1):
            self._write(builder(chunk, index, total, no_footer=no_footer))
            if progress:
                progress(index, total)
            time.sleep(self.packet_delay)

        if wait_ack:
            self._await_print_ack(total, wait_ack)

    def _await_print_ack(self, total: int, timeout: float):
        """
        等打印机确认收完。

        实测回包形如：
            cmd=0x04  TLV{0x0B: 总包数, 0x0C: 已收包号, 0x0E: 结果, 0x06: 错误码}
        收到 0x0C == 总包数 就说明整份数据都到了。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            resp = self.wait_response(Cmd.PRINT, max(0.2, deadline - time.monotonic()))
            if resp is None:
                break
            tlvs = resp.tlvs()
            index = tlvs.get(protocol.Tag.PKG_INDEX)
            error = tlvs.get(0x06)
            if error and error[0] != 0:
                raise PrinterError(f"打印机报错，错误码 {error[0]}")
            if index and int.from_bytes(index, "little") >= total:
                return resp
        return None
