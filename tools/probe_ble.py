#!/usr/bin/env python3
"""
Memobird 口袋打印机 BLE 探测工具
================================

用途:
  1. scan  —— 扫描周围 BLE 设备, 找出打印机 (看名字/厂商数据)
  2. dump  —— 连接打印机, 列出全部 GATT service / characteristic 及其属性
  3. listen—— 订阅所有 notify 特征, 实时打印设备主动上报的数据
  4. send  —— 往指定特征写入十六进制字节, 观察设备回包 (交互式摸协议)

用法:
  python3 probe_ble.py scan
  python3 probe_ble.py dump   AA:BB:CC:DD:EE:FF
  python3 probe_ble.py listen AA:BB:CC:DD:EE:FF
  python3 probe_ble.py send   AA:BB:CC:DD:EE:FF
"""

import asyncio
import sys

from bleak import BleakClient, BleakScanner

# 蓝牙 SIG 分配的 16 位 UUID 会展开成这个基底
SIG_BASE = "-0000-1000-8000-00805f9b34fb"


def short_uuid(u: str) -> str:
    """把标准 SIG UUID 缩写成 0xXXXX, 自定义 UUID 原样返回。"""
    u = u.lower()
    if u.endswith(SIG_BASE) and u.startswith("0000"):
        return "0x" + u[4:8].upper()
    return u


def describe(uuid: str) -> str:
    """已知 UUID 的可读名字, 未知则空字符串。"""
    known = {
        "0x1800": "Generic Access",
        "0x1801": "Generic Attribute",
        "0x180A": "Device Information",
        "0x180F": "Battery Service",
        "0x2A00": "Device Name",
        "0x2A19": "Battery Level",
        "0x2A24": "Model Number",
        "0x2A25": "Serial Number",
        "0x2A26": "Firmware Revision",
        "0x2A27": "Hardware Revision",
        "0x2A29": "Manufacturer Name",
        # 国产热敏打印机常见的私有服务
        "0xFF00": "常见打印服务 (通用热敏)",
        "0xAE30": "Cat-printer 类打印服务",
        "0xFFE0": "透传串口服务 (BLE-UART)",
        "0xFFF0": "透传串口服务 (BLE-UART)",
        "0x18F0": "SPP-over-BLE 打印服务",
    }
    return known.get(short_uuid(uuid), "")


async def cmd_scan(seconds: float = 10.0) -> None:
    print(f"扫描 {seconds:.0f} 秒 ...\n")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)

    if not found:
        print("没扫到任何 BLE 设备。确认蓝牙已开启, 打印机已开机。")
        return

    # 名字里带这些关键词的优先显示
    hints = ("memobird", "gugu", "printer", "mp", "gt", "g4", "teen", "ydo", "t1")
    rows = []
    for addr, (dev, adv) in found.items():
        name = adv.local_name or dev.name or "(无名)"
        score = 1 if any(h in name.lower() for h in hints) else 0
        rows.append((score, adv.rssi or -999, addr, name, adv))
    rows.sort(key=lambda r: (-r[0], -r[1]))

    for score, rssi, addr, name, adv in rows:
        mark = " <== 疑似打印机" if score else ""
        print(f"{addr}  RSSI {rssi:>4}  {name}{mark}")
        if adv.service_uuids:
            for u in adv.service_uuids:
                d = describe(u)
                print(f"    广播服务: {short_uuid(u)} {d}")
        for cid, data in (adv.manufacturer_data or {}).items():
            print(f"    厂商数据: 公司ID 0x{cid:04X}  {data.hex(' ')}")
    print(f"\n共 {len(rows)} 个设备。找到打印机后记下地址, 再跑 dump。")


async def cmd_dump(address: str) -> None:
    print(f"连接 {address} ...")
    async with BleakClient(address) as client:
        print(f"已连接。MTU = {client.mtu_size}\n")

        for service in client.services:
            d = describe(service.uuid)
            print(f"[Service] {short_uuid(service.uuid)} {d}")
            for ch in service.characteristics:
                props = ",".join(ch.properties)
                cd = describe(ch.uuid)
                print(f"    [Char] {short_uuid(ch.uuid)} ({props}) {cd}")

                # 可读的就顺手读出来, 常能拿到型号/固件版本
                if "read" in ch.properties:
                    try:
                        val = await client.read_gatt_char(ch)
                        try:
                            text = val.decode("utf-8")
                            printable = all(
                                c.isprintable() or c in "\r\n\t" for c in text
                            )
                        except UnicodeDecodeError:
                            printable = False
                            text = ""
                        shown = repr(text) if printable and text else val.hex(" ")
                        print(f"           值 = {shown}")
                    except Exception as exc:
                        print(f"           读取失败: {exc}")

                for desc in ch.descriptors:
                    print(f"           [Desc] {short_uuid(desc.uuid)}")
            print()

        # 总结出候选的写/通知通道
        writable, notifiable = [], []
        for service in client.services:
            for ch in service.characteristics:
                if {"write", "write-without-response"} & set(ch.properties):
                    writable.append(ch.uuid)
                if {"notify", "indicate"} & set(ch.properties):
                    notifiable.append(ch.uuid)

        print("=" * 60)
        print("可写特征 (往这里发打印指令):")
        for u in writable:
            print(f"    {u}")
        print("可通知特征 (设备从这里回状态):")
        for u in notifiable:
            print(f"    {u}")


async def cmd_listen(address: str) -> None:
    """订阅所有 notify 特征并持续打印, 用来观察设备主动上报什么。"""
    print(f"连接 {address} ...")
    async with BleakClient(address) as client:
        print("已连接, 开始监听 (Ctrl-C 退出)\n")

        def make_handler(uuid: str):
            def handler(_sender, data: bytearray) -> None:
                print(f"[通知] {short_uuid(uuid)}  {data.hex(' ')}")
            return handler

        count = 0
        for service in client.services:
            for ch in service.characteristics:
                if {"notify", "indicate"} & set(ch.properties):
                    try:
                        await client.start_notify(ch, make_handler(ch.uuid))
                        print(f"已订阅 {short_uuid(ch.uuid)}")
                        count += 1
                    except Exception as exc:
                        print(f"订阅 {short_uuid(ch.uuid)} 失败: {exc}")

        if not count:
            print("这个设备没有任何 notify 特征。")
            return

        print()
        while True:
            await asyncio.sleep(1.0)


async def cmd_send(address: str) -> None:
    """交互式发包: 选一个可写特征, 反复输入十六进制观察回包。"""
    print(f"连接 {address} ...")
    async with BleakClient(address) as client:
        print("已连接。\n")

        writable = []
        for service in client.services:
            for ch in service.characteristics:
                if {"write", "write-without-response"} & set(ch.properties):
                    writable.append(ch)

        if not writable:
            print("没有可写特征, 无法发包。")
            return

        # 先把所有通知都订阅上, 这样发包后能立刻看到响应
        def handler(sender, data: bytearray) -> None:
            print(f"\n  <== [通知] {short_uuid(sender.uuid)}  {data.hex(' ')}")

        for service in client.services:
            for ch in service.characteristics:
                if {"notify", "indicate"} & set(ch.properties):
                    try:
                        await client.start_notify(ch, handler)
                    except Exception:
                        pass

        print("可写特征:")
        for i, ch in enumerate(writable):
            print(f"  [{i}] {short_uuid(ch.uuid)} ({','.join(ch.properties)})")

        idx = input("\n选择序号 (回车用 0): ").strip()
        target = writable[int(idx) if idx else 0]
        no_resp = "write" not in target.properties
        print(f"\n已选 {short_uuid(target.uuid)}。输入十六进制后回车发送, 输入 q 退出。")
        print("例: 1b 40   或   1b4a50\n")

        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, input, "hex> ")
            line = line.strip()
            if line.lower() in ("q", "quit", "exit"):
                break
            if not line:
                continue
            try:
                payload = bytes.fromhex(line.replace(" ", ""))
            except ValueError:
                print("  十六进制格式不对")
                continue
            try:
                await client.write_gatt_char(target, payload, response=not no_resp)
                print(f"  ==> 已发送 {len(payload)} 字节")
            except Exception as exc:
                print(f"  发送失败: {exc}")
            await asyncio.sleep(0.4)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        return

    cmd = sys.argv[1]
    addr = sys.argv[2] if len(sys.argv) > 2 else None

    if cmd == "scan":
        secs = float(addr) if addr else 10.0
        asyncio.run(cmd_scan(secs))
    elif cmd in ("dump", "listen", "send"):
        if not addr:
            print(f"用法: python3 probe_ble.py {cmd} <蓝牙地址>")
            return
        asyncio.run({"dump": cmd_dump, "listen": cmd_listen, "send": cmd_send}[cmd](addr))
    else:
        print(__doc__)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已退出。")
