#!/usr/bin/env python3
"""
Android HCI 抓包 (btsnoop_hci.log) 解析器 —— 还原打印机的 BLE 协议流
===================================================================

这是逆向协议最省事的路子: 让手机 App 正常打印一次, 把 HCI 日志导出来,
本工具把日志里的 GATT 读写/通知全部解出来, 协议长什么样一目了然。

怎么抓日志 (Android):
  1. 设置 -> 关于手机 -> 连点"版本号"7 次, 打开开发者选项
  2. 开发者选项 -> 开启"蓝牙 HCI 信息收集日志"(Enable Bluetooth HCI snoop log)
  3. 关掉蓝牙再打开 (让日志重新开始)
  4. 用 App 连打印机, 打印一张内容简单的东西 (比如就一行字, 或一个纯黑方块)
  5. 导出日志。路径随机型不同, 常见:
       /sdcard/Android/data/btsnoop_hci.log
       /sdcard/btsnoop_hci.log
       /data/misc/bluetooth/logs/btsnoop_hci.log   (需 root)
     或者: 开发者选项 -> "错误报告" 生成 bugreport, 里面带 btsnoop 日志

用法:
  python3 decode_btsnoop.py btsnoop_hci.log              # 概览
  python3 decode_btsnoop.py btsnoop_hci.log --full       # 打印全部数据包
  python3 decode_btsnoop.py btsnoop_hci.log --save out/  # 把每条通道的字节流存成文件
"""

import argparse
import os
import struct
import sys
from collections import defaultdict

# ---------------------------------------------------------------- btsnoop

BTSNOOP_MAGIC = b"btsnoop\x00"

# H4 包类型
H4_CMD, H4_ACL, H4_SCO, H4_EVT = 0x01, 0x02, 0x03, 0x04

# ATT 操作码
ATT_OPS = {
    0x01: "Error Response",
    0x02: "Exchange MTU Request",
    0x03: "Exchange MTU Response",
    0x04: "Find Information Request",
    0x05: "Find Information Response",
    0x08: "Read By Type Request",
    0x09: "Read By Type Response",
    0x0A: "Read Request",
    0x0B: "Read Response",
    0x10: "Read By Group Type Request",
    0x11: "Read By Group Type Response",
    0x12: "Write Request",
    0x13: "Write Response",
    0x16: "Prepare Write Request",
    0x17: "Prepare Write Response",
    0x18: "Execute Write Request",
    0x19: "Execute Write Response",
    0x1B: "Handle Value Notification",
    0x1D: "Handle Value Indication",
    0x1E: "Handle Value Confirmation",
    0x52: "Write Command",
    0xD2: "Signed Write Command",
}

# 真正携带业务数据的几种 PDU
DATA_OPS = {0x12, 0x52, 0x1B, 0x1D, 0x0B, 0xD2}


def read_records(path):
    """逐条读出 btsnoop 记录, 产出 (timestamp_us, is_received, payload)。"""
    with open(path, "rb") as fh:
        header = fh.read(16)
        if len(header) < 16 or not header.startswith(BTSNOOP_MAGIC):
            sys.exit(f"不是 btsnoop 文件 (magic 不对): {path}")
        _version, datalink = struct.unpack(">II", header[8:16])
        if datalink not in (1001, 1002, 1003, 1004):
            print(f"警告: 未见过的 datalink 类型 {datalink}, 仍按 H4 解析", file=sys.stderr)

        while True:
            hdr = fh.read(24)
            if len(hdr) < 24:
                return
            _orig_len, incl_len, flags, _drops, ts = struct.unpack(">IIIIq", hdr)
            data = fh.read(incl_len)
            if len(data) < incl_len:
                return
            yield ts, bool(flags & 0x01), data


# ---------------------------------------------------------- 连接与句柄跟踪

class Session:
    """跟踪一次抓包里的所有 BLE 连接、句柄到 UUID 的映射, 以及 ATT 数据。"""

    def __init__(self):
        # 连接句柄 -> 对端地址
        self.conn_addr = {}
        # 连接句柄 -> ACL 重组缓冲
        self.reasm = {}
        # (连接句柄, ATT句柄) -> UUID 字符串
        self.handle_uuid = {}
        # 最近一次 Read By Type Request 的类型, 用于解读响应
        self.pending_type = {}
        # 事件流: (时间, 方向, 连接句柄, ATT句柄, 操作码, 数据)
        self.events = []

    # -------------------------------------------------- HCI 事件 (取地址)
    def handle_event(self, data):
        if len(data) < 2:
            return
        code, plen = data[0], data[1]
        body = data[2:2 + plen]

        # LE Meta Event
        if code == 0x3E and body:
            sub = body[0]
            # LE Connection Complete / Enhanced Connection Complete
            if sub in (0x01, 0x0A) and len(body) >= 10:
                status = body[1]
                handle = struct.unpack("<H", body[2:4])[0] & 0x0FFF
                if status == 0:
                    addr = body[6:12][::-1]
                    self.conn_addr[handle] = ":".join(f"{b:02X}" for b in addr)

        # Disconnection Complete
        elif code == 0x05 and len(body) >= 3:
            handle = struct.unpack("<H", body[1:3])[0] & 0x0FFF
            self.reasm.pop(handle, None)

    # ------------------------------------------------------- ACL / L2CAP
    def handle_acl(self, ts, is_rx, data):
        if len(data) < 4:
            return
        handle_flags, total_len = struct.unpack("<HH", data[:4])
        handle = handle_flags & 0x0FFF
        pb = (handle_flags >> 12) & 0x03
        payload = data[4:4 + total_len]

        if pb == 0x01:  # 续包, 拼到缓冲上
            buf = self.reasm.get(handle)
            if buf is None:
                return
            buf["data"] += payload
        else:  # 首包
            if len(payload) < 4:
                return
            l2_len, cid = struct.unpack("<HH", payload[:4])
            self.reasm[handle] = {"len": l2_len, "cid": cid, "data": payload[4:]}
            buf = self.reasm[handle]

        buf = self.reasm.get(handle)
        if buf is None or len(buf["data"]) < buf["len"]:
            return  # 还没收齐

        full = buf["data"][:buf["len"]]
        cid = buf["cid"]
        del self.reasm[handle]

        if cid == 0x0004:  # ATT
            self.handle_att(ts, is_rx, handle, full)

    # --------------------------------------------------------------- ATT
    def handle_att(self, ts, is_rx, conn, pdu):
        if not pdu:
            return
        op = pdu[0]
        body = pdu[1:]

        # 学习句柄 -> UUID 的映射, 这样后面能显示成可读的 UUID
        if op == 0x08 and len(body) >= 6:  # Read By Type Request
            self.pending_type[conn] = struct.unpack("<H", body[4:6])[0]

        elif op == 0x09 and len(body) >= 1:  # Read By Type Response
            if self.pending_type.get(conn) == 0x2803:  # 特征声明
                item_len = body[0]
                items = body[1:]
                for i in range(0, len(items) - item_len + 1, item_len):
                    entry = items[i:i + item_len]
                    if len(entry) < 5:
                        continue
                    # 声明句柄(2) 属性(1) 值句柄(2) UUID(2 或 16)
                    value_handle = struct.unpack("<H", entry[3:5])[0]
                    uuid_raw = entry[5:]
                    if len(uuid_raw) == 2:
                        uuid = f"0x{struct.unpack('<H', uuid_raw)[0]:04X}"
                    elif len(uuid_raw) == 16:
                        b = uuid_raw[::-1]
                        uuid = (f"{b[:4].hex()}-{b[4:6].hex()}-{b[6:8].hex()}"
                                f"-{b[8:10].hex()}-{b[10:].hex()}")
                    else:
                        uuid = uuid_raw.hex()
                    self.handle_uuid[(conn, value_handle)] = uuid

        # 记录真正带数据的 PDU
        if op in DATA_OPS:
            if op in (0x12, 0x52, 0x1B, 0x1D, 0xD2) and len(body) >= 2:
                att_handle = struct.unpack("<H", body[:2])[0]
                value = body[2:]
            else:  # Read Response 没有句柄
                att_handle = None
                value = body
            self.events.append((ts, is_rx, conn, att_handle, op, value))


# ------------------------------------------------------------------ 输出

def uuid_for(sess, conn, handle):
    if handle is None:
        return "?"
    return sess.handle_uuid.get((conn, handle), f"句柄 0x{handle:04X}")


def main():
    ap = argparse.ArgumentParser(description="解析 btsnoop_hci.log, 还原 BLE 协议")
    ap.add_argument("logfile", help="btsnoop_hci.log 路径")
    ap.add_argument("--full", action="store_true", help="打印每一个数据包")
    ap.add_argument("--save", metavar="DIR", help="把每条通道的字节流存成文件")
    ap.add_argument("--addr", help="只看某个蓝牙地址的连接")
    ap.add_argument("--max-hex", type=int, default=48, help="每行最多显示多少字节")
    args = ap.parse_args()

    sess = Session()
    for ts, is_rx, packet in read_records(args.logfile):
        if not packet:
            continue
        ptype, rest = packet[0], packet[1:]
        if ptype == H4_ACL:
            sess.handle_acl(ts, is_rx, rest)
        elif ptype == H4_EVT:
            sess.handle_event(rest)

    if not sess.events:
        print("日志里没有解出任何 ATT 数据。可能这台打印机走的是经典蓝牙 SPP,")
        print("而不是 BLE —— 那样要看的是 RFCOMM 而非 ATT。")
        return

    # 概览
    print("=" * 70)
    print("连接:")
    for handle, addr in sess.conn_addr.items():
        print(f"  连接句柄 0x{handle:04X}  对端 {addr}")
    if not sess.conn_addr:
        print("  (日志里没抓到连接建立事件, 只能按连接句柄区分)")

    # 按通道统计
    stats = defaultdict(lambda: {"count": 0, "bytes": 0, "dirs": set()})
    for ts, is_rx, conn, handle, op, value in sess.events:
        if args.addr and sess.conn_addr.get(conn, "").upper() != args.addr.upper():
            continue
        key = (conn, handle, op)
        s = stats[key]
        s["count"] += 1
        s["bytes"] += len(value)
        s["dirs"].add("收" if is_rx else "发")

    print("\n" + "=" * 70)
    print("通道统计 (按数据量排序 —— 量最大的那条基本就是图像数据通道):")
    print(f"{'方向':<6}{'UUID / 句柄':<40}{'操作':<28}{'包数':>7}{'字节':>10}")
    for (conn, handle, op), s in sorted(
        stats.items(), key=lambda kv: -kv[1]["bytes"]
    ):
        print(f"{'/'.join(sorted(s['dirs'])):<6}"
              f"{uuid_for(sess, conn, handle):<40}"
              f"{ATT_OPS.get(op, hex(op)):<28}"
              f"{s['count']:>7}{s['bytes']:>10}")

    # 逐包明细
    if args.full:
        print("\n" + "=" * 70)
        print("数据包明细:")
        t0 = sess.events[0][0]
        for ts, is_rx, conn, handle, op, value in sess.events:
            if args.addr and sess.conn_addr.get(conn, "").upper() != args.addr.upper():
                continue
            arrow = "<==" if is_rx else "==>"
            hexs = value[:args.max_hex].hex(" ")
            more = f" ... (共 {len(value)} 字节)" if len(value) > args.max_hex else ""
            print(f"[{(ts - t0) / 1e6:9.3f}s] {arrow} {uuid_for(sess, conn, handle):<38}"
                  f"{ATT_OPS.get(op, hex(op)):<26} {hexs}{more}")

    # 导出字节流
    if args.save:
        os.makedirs(args.save, exist_ok=True)
        streams = defaultdict(bytearray)
        for ts, is_rx, conn, handle, op, value in sess.events:
            if args.addr and sess.conn_addr.get(conn, "").upper() != args.addr.upper():
                continue
            direction = "rx" if is_rx else "tx"
            uuid = uuid_for(sess, conn, handle).replace(":", "_").replace(" ", "_")
            streams[f"{direction}_{uuid}"] += value
        for name, data in streams.items():
            path = os.path.join(args.save, f"{name}.bin")
            with open(path, "wb") as fh:
                fh.write(bytes(data))
            print(f"已保存 {path}  ({len(data)} 字节)")

    print("\n提示: 发送方向 (==>) 里字节数最大的那条通道就是图像数据。")
    print("      用 --save 导出后, 可以直接把它当位图来看, 常常一眼就能看出宽度。")


if __name__ == "__main__":
    main()
