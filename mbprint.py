#!/usr/bin/env python3
"""
咕咕机离线打印工具（命令行）

    python3 mbprint.py scan
    python3 mbprint.py info    AA:BB:CC:DD:EE:FF
    python3 mbprint.py text    AA:BB:CC:DD:EE:FF "要打印的文字"
    python3 mbprint.py image   AA:BB:CC:DD:EE:FF photo.jpg
    python3 mbprint.py qr      AA:BB:CC:DD:EE:FF "https://example.com"
    python3 mbprint.py density AA:BB:CC:DD:EE:FF 9
    python3 mbprint.py led      AA:BB:CC:DD:EE:FF off
    python3 mbprint.py shutdown AA:BB:CC:DD:EE:FF 60

常用选项：
    --width 384|576   打印宽度，默认 384（GO Pro/Teen）
    --no-dither       图片用固定阈值而不是抖动，线稿/文字更干净
    --threshold N     配合 --no-dither 使用，默认 128
    --invert          反色
    --native          文字用打印机内置字体（快，但只支持 GBK）
    --font-size N     文字渲染成图片时的字号，默认 24
"""

import argparse
import sys

from memobird import MemobirdPrinter, PrinterError, adapter_available, scan
from memobird import transport
from memobird.printer import NAME_HINTS


def cmd_scan(args):
    serial_mode = transport.default_backend() == "serial"

    if not adapter_available():
        if serial_mode:
            print("没有 pyserial。这个平台要靠虚拟串口连打印机：")
            print("  pip install pyserial")
            reason = transport.rfcomm_unavailable_reason()
            if reason:
                print("\n" + reason)
        else:
            print("没有检测到蓝牙适配器。请插入 USB 蓝牙棒，并确认 bluetooth 服务已启动：")
            print("  sudo systemctl start bluetooth")
        return 1

    if serial_mode:
        print("当前平台走虚拟串口，列出可用串口：\n")
        devices = scan(args.timeout)
        if not devices:
            print("没有找到串口。请先在系统蓝牙设置里配对打印机，")
            print("配对后会出现两个 COM 口，要用其中『传出』的那个。")
            return 1
    else:
        print(f"扫描中（约 {args.timeout} 秒）…\n")
        devices = scan(args.timeout)
        if not devices:
            print("没扫到设备。确认打印机已开机且未进入休眠。")
            return 1

    for addr, name in devices:
        mark = "  <== 疑似打印机" if any(h in name.lower() for h in NAME_HINTS) else ""
        print(f"{addr}  {name}{mark}")
    return 0


def _connect(args):
    """只构造，不连接 —— 连接交给外层的 with 语句（MemobirdPrinter.__enter__）。"""
    return MemobirdPrinter(args.address, width=args.width,
                           channel=getattr(args, "channel", None),
                           backend=getattr(args, "backend", None))


def cmd_info(args):
    with _connect(args) as printer:
        info = printer.handshake()
        print(f"固件版本   {info.version}")
        print(f"电量       {info.battery}%  (原始值 {info.battery_raw})")
        print(f"打印浓度   {info.print_deep}")
        print(f"指示灯     {'开' if info.led_on else '关'}")
        print(f"自动关机   {info.shutdown} 分钟")
        print(f"错误码     {info.error_code}")
    return 0


def cmd_text(args):
    with _connect(args) as printer:
        printer.handshake()
        if args.native:
            printer.print_text_native(args.text, bold=args.bold,
                                      underline=args.underline, feed=not args.no_feed)
        else:
            printer.print_text_as_image(args.text, font_size=args.font_size,
                                        font_path=args.font, align=args.align,
                                        feed=not args.no_feed,
                                        progress=_progress)
    print("\n已发送。")
    return 0


def cmd_image(args):
    from PIL import Image

    image = Image.open(args.path)
    with _connect(args) as printer:
        printer.handshake()
        printer.print_image(image, dither=not args.no_dither,
                            threshold=args.threshold, invert=args.invert,
                            feed=not args.no_feed, progress=_progress)
    print("\n已发送。")
    return 0


def cmd_qr(args):
    with _connect(args) as printer:
        printer.handshake()
        printer.print_qrcode(args.content, feed=not args.no_feed)
    print("已发送。")
    return 0


def cmd_density(args):
    with _connect(args) as printer:
        printer.handshake()
        actual = printer.set_density(args.value)
    print(f"浓度已设为 {actual}")
    return 0


def cmd_led(args):
    with _connect(args) as printer:
        printer.handshake()
        actual = printer.set_led(args.state == "on")
    print(f"指示灯已{'打开' if actual else '关闭'}")
    return 0


def cmd_shutdown(args):
    with _connect(args) as printer:
        printer.handshake()
        actual = printer.set_auto_shutdown(args.minutes)
    print(f"自动关机时间已设为 {actual} 分钟")
    return 0


def _progress(done, total):
    bar = int(done / total * 30)
    sys.stdout.write(f"\r发送中 [{'#' * bar}{'.' * (30 - bar)}] {done}/{total}")
    sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(
        description="咕咕机离线打印（不需要联网/登录）",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("address",
                       help="蓝牙地址（Linux，如 AA:BB:CC:DD:EE:FF）"
                            "或串口名（Windows/macOS，如 COM3）")
        p.add_argument("--width", type=int, default=384, choices=[384, 576],
                       help="打印宽度（点），默认 384")
        p.add_argument("--no-feed", action="store_true", help="打完不走纸")
        p.add_argument("--channel", type=int, default=None,
                       help="强制指定 RFCOMM 通道，默认 1（不通才查 SDP）")
        p.add_argument("--backend", choices=["rfcomm", "serial"], default=None,
                       help="强制传输后端，默认按地址形态和平台自动判断")

    p = sub.add_parser("scan", help="扫描附近的蓝牙设备")
    p.add_argument("--timeout", type=int, default=10)
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("info", help="连接并显示设备信息")
    add_common(p)
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("text", help="打印文字")
    add_common(p)
    p.add_argument("text")
    p.add_argument("--native", action="store_true", help="用打印机内置字体（仅 GBK）")
    p.add_argument("--bold", action="store_true", help="加粗，仅 --native 有效")
    p.add_argument("--underline", action="store_true", help="下划线，仅 --native 有效")
    p.add_argument("--font-size", type=int, default=24)
    p.add_argument("--font", help="字体文件路径")
    p.add_argument("--align", default="left", choices=["left", "center", "right"])
    p.set_defaults(func=cmd_text)

    p = sub.add_parser("image", help="打印图片")
    add_common(p)
    p.add_argument("path")
    p.add_argument("--no-dither", action="store_true")
    p.add_argument("--threshold", type=int, default=128)
    p.add_argument("--invert", action="store_true")
    p.set_defaults(func=cmd_image)

    p = sub.add_parser("qr", help="打印二维码")
    add_common(p)
    p.add_argument("content")
    p.set_defaults(func=cmd_qr)

    p = sub.add_parser("density", help="设置打印浓度")
    add_common(p)
    p.add_argument("value", type=int, help="GO Pro 参考：淡 3 / 中 5 / 深 9")
    p.set_defaults(func=cmd_density)

    p = sub.add_parser("led", help="开关指示灯")
    add_common(p)
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=cmd_led)

    p = sub.add_parser("shutdown", help="设置自动关机时间")
    add_common(p)
    p.add_argument("minutes", type=int,
                   help="分钟，App 给的档位是 10/30/60/120/180/240")
    p.set_defaults(func=cmd_shutdown)

    args = parser.parse_args()
    try:
        return args.func(args)
    except PrinterError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
