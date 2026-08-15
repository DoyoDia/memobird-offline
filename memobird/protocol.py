"""
Memobird 咕咕机 蓝牙协议实现
===========================

协议是从官方 App (Memobird Pro 3.7.12) 的 `cn.memobird.gtx` SDK 逆向出来的。
传输走经典蓝牙 RFCOMM/SPP，不是 BLE。

帧格式
------
    AA | 长度(2字节 小端) | 命令(1字节) | 负载 | 校验和(1字节)

    长度   = 1 + len(负载)          # 含命令字节本身
    校验和 = (-所有前面字节之和) & 0xFF
    也就是说：整帧所有字节相加 & 0xFF == 0

负载内部是 TLV 序列
------------------
    标签(1字节) | 长度(2字节 小端) | 值
"""

import struct

# ---------------------------------------------------------------- 常量

FRAME_HEADER = 0xAA

# 每包数据的最大字节数（App 里写死 1024）
CHUNK_SIZE = 1024


class Cmd:
    """帧的命令字节。"""
    HANDSHAKE = 0x01        # 握手 / 取设备信息
    GET_STATUS = 0x02       # 取状态
    SET_CONFIG = 0x03       # 改设置
    PRINT = 0x04            # 打印
    UPDATE_FW = 0x05        # 固件升级
    UPDATE_ICON = 0x06      # 图标升级
    PRINTER_STATE = 0x0A    # 打印机状态
    PAPER_STATUS = 0x0B     # 标签纸状态
    CUSTOM_ICON = 0x0C      # 自定义图标
    CLEAR_ICON = 0x0D       # 清除自定义图标
    SET_USER_ID = 0x0E      # 设置 UserId (G5SE)


class Tag:
    """负载里 TLV 的标签。"""
    # —— 打印内容 ——
    TEXT = 0x07             # 文本，GBK 编码
    IMAGE = 0x08            # 图像，1bpp BMP 文件的分片
    QRCODE = 0x09           # 二维码内容，UTF-8
    ICON = 0x0A             # 内置图标编号，1 字节
    CONTENT_TYPE = 0x0D     # 内容类型：0=文本 2=二维码
    # —— 分包 ——
    PKG_TOTAL = 0x0B        # 本次打印的总包数，2 字节小端
    PKG_INDEX = 0x0C        # 当前包序号（从 1 开始），2 字节小端
    # —— 排版开关 ——
    UNDERLINE = 0x10        # 下划线：0x82 开 / 0x00 关
    BOLD = 0x11             # 加粗：0x01 开 / 0x00 关
    LONG_PICTURE = 0x16     # 长图模式
    NO_PAPER_HEADER = 0x17  # 不打页首留白
    NO_PAPER_FOOTER = 0x18  # 不打页尾留白


class Setting:
    """SET_CONFIG(0x03) 能改的设置项。"""
    PRINT_DEEP = 0x02       # 打印浓度（老接口）
    DEVICE_LED = 0x03       # 指示灯
    AUTO_SHUTDOWN = 0x13    # 自动关机时间（分钟）
    PRINT_DEEP_NEW = 0x19   # 打印浓度（新接口）
    BATTERY_VALUE = 0x1A    # 电量


# App 里 SETTING.TYPE_* 到实际标签的映射（对应 d.a(int,int)）
SETTING_BY_TYPE = {
    0: Setting.PRINT_DEEP,
    1: Setting.DEVICE_LED,
    2: Setting.AUTO_SHUTDOWN,
    4: Setting.PRINT_DEEP_NEW,
    5: Setting.BATTERY_VALUE,
}


class PrintType:
    TEXT = 1
    BARCODE = 2
    QRCODE = 3
    ICON = 4
    IMAGE = 5


# 设备型号 -> 打印宽度（点）。来自 cn.memobird.study.utils.s.java:420
_WIDE_MODELS = {702, 703, 210, 212, 501, 704, 707, 708, 710, 723, 728}


def print_width_for(device_type: int) -> int:
    """按 deviceType 返回打印宽度（点）。"""
    return 576 if device_type in _WIDE_MODELS else 384


# 蓝牙广播名 -> deviceType。来自 res/raw/paper_deep_config.txt
DEVICE_TYPES = {
    "G2 C": 206,
    "Toaster": 210,
    "MEMOBIRD GT1": 401,
    "MEMOBIRD GO": 701,
    "MEMOBIRD G4": 702,
    "YD G4": 703,
    "MEMOBIRD G5SE": 704,
    "MEMOBIRD GO Pro": 706,
    "JIANYIBEE G4HD": 707,
    "MEMOBIRD G4HD": 708,
    "YDO022": 711,
    "MEMOBIRD GO PRO C": 712,
    "YDO032": 713,
    "MEMOBIRD Teen": 721,
    "YDO041": 722,
    "MEMOBIRD G4HD C": 723,
    "Baidu Translate Printer": 724,
    "YDO042": 725,
    "Memobird Teen": 726,
    "Baidu Translate-Printer": 727,
    "MEMOBIRD TeenHD": 728,
    "MEMOBIRD T1": 801,
    "MEMOBIRD T1HD": 802,
}


# ------------------------------------------------------------ 组包

def tlv(tag: int, value: bytes) -> bytes:
    """一个 TLV 元素：标签(1) + 长度(2 小端) + 值。"""
    return bytes([tag]) + struct.pack("<H", len(value)) + value


def frame(cmd: int, payload: bytes = b"") -> bytes:
    """套一层外层帧，自动算长度和校验和。"""
    body = bytes([cmd]) + payload
    head = bytes([FRAME_HEADER]) + struct.pack("<H", len(body))
    checksum = (-sum(head + body)) & 0xFF
    return head + body + bytes([checksum])


def _u16le(value: int) -> bytes:
    return bytes([value % 256, (value // 256) & 0xFF])


# ------------------------------------------------------- 具体指令

def cmd_handshake() -> bytes:
    """握手，同时取回固件版本/电量/浓度等设备信息。"""
    return frame(Cmd.HANDSHAKE)


def cmd_paper_status() -> bytes:
    """查询标签纸状态。"""
    return frame(Cmd.PAPER_STATUS)


def cmd_set(setting_tag: int, value: int) -> bytes:
    """改一项设置。setting_tag 用 Setting 里的常量。"""
    return frame(Cmd.SET_CONFIG, tlv(setting_tag, bytes([value & 0xFF])))


def cmd_set_density(value: int, new_interface: bool = False) -> bytes:
    """
    设置打印浓度。各机型的取值范围见 res/raw/paper_deep_config.txt。

    默认走老接口(0x02)：实测 GO PRO 固件 1.0 上新接口(0x19)虽然回 ACK 但不生效。
    """
    tag = Setting.PRINT_DEEP_NEW if new_interface else Setting.PRINT_DEEP
    return cmd_set(tag, value)


def cmd_set_auto_shutdown(minutes: int) -> bytes:
    """设置自动关机时间，App 里给的档位是 10/30/60/120/180/240 分钟。"""
    return cmd_set(Setting.AUTO_SHUTDOWN, minutes)


def _layout_flags(long_picture=False, no_header=False, no_footer=False) -> bytes:
    """排版开关。App 里只有开启时才会带上对应 TLV，关闭时整条省略。"""
    out = b""
    if long_picture:
        out += tlv(Tag.LONG_PICTURE, b"\x00")
    if no_header:
        out += tlv(Tag.NO_PAPER_HEADER, b"\x00")
    if no_footer:
        out += tlv(Tag.NO_PAPER_FOOTER, b"\x00")
    return out


def print_image_packet(chunk: bytes, index: int, total: int,
                       long_picture=False, no_header=False, no_footer=False) -> bytes:
    """
    一包图像数据。对应 App 的 h.d() -> d.c(b2, b3, a2, d.c(chunk))。
    负载顺序：总包数 | 当前包号 | 排版开关 | 图像分片
    """
    payload = (
        tlv(Tag.PKG_TOTAL, _u16le(total))
        + tlv(Tag.PKG_INDEX, _u16le(index))
        + _layout_flags(long_picture, no_header, no_footer)
        + tlv(Tag.IMAGE, chunk)
    )
    return frame(Cmd.PRINT, payload)


def print_text_packet(chunk: bytes, index: int, total: int,
                      bold=False, underline=False,
                      no_header=False, no_footer=False) -> bytes:
    """
    一包文本数据（GBK 编码）。对应 App 的 h.a() -> d.b(b2, b3, a2, ...)。
    注意 d.b() 会把参数重排成 b2 | a2 | b3 | 内容，所以这里顺序和图像那条不一样。
    """
    content = (
        tlv(Tag.CONTENT_TYPE, b"\x00")
        + tlv(Tag.BOLD, b"\x01" if bold else b"\x00")
        + tlv(Tag.UNDERLINE, b"\x82" if underline else b"\x00")
        + tlv(Tag.TEXT, chunk)
    )
    payload = (
        tlv(Tag.PKG_TOTAL, _u16le(total))
        + _layout_flags(False, no_header, no_footer)
        + tlv(Tag.PKG_INDEX, _u16le(index))
        + content
    )
    return frame(Cmd.PRINT, payload)


def print_qrcode_packet(text: bytes, index: int, total: int) -> bytes:
    """二维码。对应 h.c() -> d.a(b2, b3, d.b(bytes))。"""
    payload = (
        tlv(Tag.PKG_TOTAL, _u16le(total))
        + tlv(Tag.PKG_INDEX, _u16le(index))
        + tlv(Tag.CONTENT_TYPE, b"\x02")
        + tlv(Tag.QRCODE, text)
    )
    return frame(Cmd.PRINT, payload)


def print_icon_packet(icon_id: int, index: int, total: int) -> bytes:
    """打印机内置图标。对应 h.b() -> d.a(b2, b3, d.a(bytes))。"""
    payload = (
        tlv(Tag.PKG_TOTAL, _u16le(total))
        + tlv(Tag.PKG_INDEX, _u16le(index))
        + tlv(Tag.ICON, bytes([icon_id & 0xFF]))
    )
    return frame(Cmd.PRINT, payload)


def wakeup_packets(count: int = 2) -> list:
    """
    打印前的唤醒/冲刷：连发 2 个 1024 字节的全零块，每块间隔 100ms。
    对应 App 的 h.a()（私有静态方法）。不发这个有些机型不响应。
    """
    return [b"\x00" * CHUNK_SIZE for _ in range(count)]


def chunks(data: bytes, size: int = CHUNK_SIZE):
    """把数据切成 size 大小的分片。"""
    for i in range(0, len(data), size):
        yield data[i:i + size]


def packet_count(data: bytes, size: int = CHUNK_SIZE) -> int:
    """算一段数据要切成几包（对应 h.a(byte[])）。"""
    if not data:
        return 0
    return len(data) // size + (1 if len(data) % size else 0)


# ------------------------------------------------------------ 解包

class Response:
    """一帧设备返回。"""

    def __init__(self, cmd: int, payload: bytes, raw: bytes):
        self.cmd = cmd
        self.payload = payload
        self.raw = raw

    def tlvs(self) -> dict:
        """把负载按 TLV 拆开，返回 {标签: 值}。"""
        out = {}
        i = 0
        while i + 3 <= len(self.payload):
            tag = self.payload[i]
            length = struct.unpack("<H", self.payload[i + 1:i + 3])[0]
            value = self.payload[i + 3:i + 3 + length]
            if len(value) < length:
                break
            out[tag] = value
            i += 3 + length
        return out

    def __repr__(self):
        return f"<Response cmd=0x{self.cmd:02X} payload={self.payload.hex(' ')}>"


def parse_frames(buffer: bytes):
    """
    从字节流里解出完整帧，返回 (帧列表, 剩余未解析字节)。

    App 收包时按 长度+5 取帧（见 c.c()），而发包是 长度+4（见 d.a()）。
    这里两种都试，以校验和是否为 0 为准。
    """
    frames = []
    i = 0
    while i < len(buffer):
        if buffer[i] != FRAME_HEADER:
            i += 1  # 不是帧头，往前挪一个字节继续找
            continue
        if i + 3 > len(buffer):
            break
        length = struct.unpack("<H", buffer[i + 1:i + 3])[0]

        matched = False
        for total in (length + 4, length + 5):
            if i + total > len(buffer):
                continue
            candidate = buffer[i:i + total]
            if sum(candidate) & 0xFF == 0:
                frames.append(Response(candidate[3], candidate[4:total - 1], candidate))
                i += total
                matched = True
                break
        if matched:
            continue

        # 数据还没收全就先退出，等更多字节
        if i + length + 5 > len(buffer):
            break
        # 收全了却校验不过，跳过这个帧头继续找
        i += 1

    return frames, buffer[i:]


class DeviceInfo:
    """握手(0x01)返回里解出的设备信息。字段含义对照 GTXDeviceInfo。"""

    def __init__(self, tlvs: dict):
        def one(tag, default=0):
            v = tlvs.get(tag)
            return v[0] if v else default

        self.version_raw = one(1)
        self.version = f"{self.version_raw / 10.0:.1f}"
        self.print_deep = one(2)
        self.led_on = one(3) == 1
        self.battery_raw = one(4)
        self.error_code = one(6)
        self.shutdown = one(0x13)
        self.battery = _battery_percent(self.battery_raw)

    def __repr__(self):
        return (f"<DeviceInfo 固件={self.version} 浓度={self.print_deep} "
                f"指示灯={'开' if self.led_on else '关'} 电量={self.battery}% "
                f"自动关机={self.shutdown}分钟 错误码={self.error_code}>")


def _battery_percent(raw: int) -> int:
    """
    电量原始值 -> 百分比。

    GO Pro C / Teen / YDO 这一类机型用的是 HandTask.getNewElectricValue()，
    和老机型的换算表不一样。这里用新算法。
    """
    if 76 <= raw <= 83:
        return 100 - (83 - raw) * 9
    return {75: 33, 74: 28, 73: 22, 72: 15}.get(raw, 10 if raw <= 71 else 100)


class DeviceState:
    """DEVICE_STATE：设备状态码。"""
    NORMAL = 0
    NO_PAPER = 1
    OVER_TEMP = 2
    NO_PAPER_AND_OVER_TEMP = 3
    LOW_BATTERY = 4
    NORMAL_BATTERY = 5

    NAMES = {
        0: "正常",
        1: "缺纸",
        2: "过热",
        3: "缺纸且过热",
        4: "电量低",
        5: "电量正常",
    }
