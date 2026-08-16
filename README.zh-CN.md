<p align="center">
  <img src="assets/icon.png" alt="memobird-offline" width="120">
</p>

<h1 align="center">memobird-offline</h1>

**咕咕机（Memobird）口袋热敏打印机的离线蓝牙驱动。**

咕咕机是围绕云服务设计的。云服务停了之后，官方 App 无法登录，硬件仅仅因为依赖关系
就变成了砖头。这个项目重新实现了打印机的蓝牙协议，让设备在没有账号、没有服务器、
没有网络的情况下继续工作。

协议从官方安卓 App 中还原，完整规格见 **[PROTOCOL.md](PROTOCOL.md)** ——
据我们所知，这是该协议的第一份公开文档。

**状态：** 已在真机（MEMOBIRD GO PRO，固件 1.0）上端到端验证。握手、读设备信息、
图片打印、内置字体文字、二维码、浓度设置均已对着实物确认。

[English](README.md)

---

## 快速开始

Windows 用户可以直接下载打包好的图形界面：到 [Releases](../../releases) 拿
`memobird-offline.exe`，单文件、免安装、不需要装 Python。

从源码用：

```bash
pip install pillow          # Windows/macOS 还要 pyserial
```

```bash
python3 mbprint.py scan                            # 找到打印机
python3 mbprint.py info  AA:BB:CC:DD:EE:FF         # 固件、电量、浓度
python3 mbprint.py image AA:BB:CC:DD:EE:FF cat.jpg # 打印图片
python3 mbprint.py text  AA:BB:CC:DD:EE:FF "你好"   # 打印文字
python3 mbprint.py qr    AA:BB:CC:DD:EE:FF "https://example.com"

python3 mbprint.py density  AA:BB:CC:DD:EE:FF 9    # 打印浓度
python3 mbprint.py led      AA:BB:CC:DD:EE:FF off  # 指示灯
python3 mbprint.py shutdown AA:BB:CC:DD:EE:FF 60   # 自动关机分钟数
```

写设备设置时都会**读回校验**：打印机的「成功」回包并不可信（见 PROTOCOL.md）。

图形界面会按实际点阵预览打印效果：

```bash
python3 mbgui.py
```

也可以当库用：

```python
from PIL import Image
from memobird import MemobirdPrinter

with MemobirdPrinter("AA:BB:CC:DD:EE:FF", width=384) as printer:
    print(printer.handshake())          # 固件、电量、浓度…
    printer.set_density(9)
    printer.print_image(Image.open("cat.jpg"))
    printer.print_text_as_image("离线打印", font_size=28, align="center")
    printer.print_qrcode("https://example.com")
```

## 环境要求

需要一个真正的蓝牙适配器。这些打印机走的是**经典蓝牙 RFCOMM/SPP，不是 BLE**——
纯 Wi-Fi 网卡再高端也用不了。几十块的 CSR8510 或 RTL8761B USB 蓝牙棒就够。

### Linux

直接走 RFCOMM 连接，不需要事先配对。

```bash
sudo apt install bluez          # 提供 hcitool / sdptool
sudo systemctl start bluetooth
pip install pillow
```

> **Anaconda 的 Python 用不了。** 它编译时没带蓝牙支持，`socket.AF_BLUETOOTH`
> 根本不存在，报错看起来却像是"没有适配器"，很容易误判。改用系统自带的解释器即可：
> `/usr/bin/python3 mbprint.py …`。驱动会自动识别这种情况并明确提示。

### Windows / macOS

这两个平台没有 `AF_BLUETOOTH`，改走系统为已配对 SPP 设备创建的虚拟串口。

1. 在系统蓝牙设置里配对打印机
2. Windows 会分配两个 COM 口，用其中**传出**的那个
3. 把地址换成串口名即可：`mbprint.py info COM3`

```bash
pip install pillow pyserial
```

## 支持的机型

所有咕咕机蓝牙机型共用同一套协议，包括网易有道（`YDO0xx`）和百度翻译机等贴牌产品。

| 打印宽度 | 机型 |
|---|---|
| **384 点** | GO、GO Pro、GO PRO C、G2 C、GT1、Teen、YDO022/032/041/042、百度翻译打印机 |
| **576 点** | G4、G4HD、G4HD C、G5SE、YD G4、JIANYIBEE G4HD、TeenHD、Toaster |

宽幅机型加 `--width 576`。完整的 `deviceType` 对照表和各机型浓度档位见
[PROTOCOL.md](PROTOCOL.md)。

目前只在 GO PRO 上做过真机测试。**非常欢迎其他机型的测试反馈**，请提 issue。

## 项目结构

| 路径 | 作用 |
|---|---|
| `memobird/protocol.py` | 帧与 TLV 的组包解包。纯逻辑，无 IO |
| `memobird/imaging.py` | 图像 → 1bpp BMP，文字渲染 |
| `memobird/transport.py` | RFCOMM（Linux）与串口（Windows/macOS）两种后端 |
| `memobird/printer.py` | 连接管理与高层打印接口 |
| `mbprint.py` | 命令行工具 |
| `mbgui.py` | 带预览的图形界面 |
| `test_protocol.py` | 协议编解码自检 |
| `test_transport.py` | 完整收发回路的回环测试 |
| `PROTOCOL.md` | 完整协议规格 |
| `tools/decode_btsnoop.py` | 安卓 HCI 抓包解析器，用于扩展协议 |
| `tools/probe_ble.py` | BLE 探测工具，用于 Wi-Fi 机型的配网路径 |

```bash
python3 test_protocol.py     # 60+ 项：帧结构、TLV、BMP 字节布局
python3 test_transport.py    # 用 socketpair 冒充打印机跑完整收发
```

两者都不需要硬件，CI 里会在 Linux 和 Windows 上各跑一遍。

## 逆向过程

APK 使用 360 加固，`classes.dex` 里只有四个壳类，真实代码是紧随其后约 12 MB 的
加密块（魔数 `qh\0\1`）。其元数据头只是简单的 `XOR 0xC6`，而尾部一大段区域竟然是
**未加密的** Dalvik 字节码——但字符串表是真加密的，而所有 UUID 和指令常量恰好都在
那里。静态脱壳因此走不通，最终改用动态脱壳拿到 dex。

之后协议就落在 `cn.memobird.gtx` 包里。有两个细节值得一提：

- 名为 `BleUtil` 的类根本不用 BLE，它开的是 RFCOMM 套接字。App 里真正的 BLE 代码是
  Espressif BluFi，只用于其他机型的 Wi-Fi 配网——这是个很容易走进去的岔路。
- 图像以完整的 1bpp BMP 文件发送，其 `biHeight` 为**正数、但像素行自上而下排列**，
  这与 BMP 规范矛盾。打印机就认这个，所以必须照抄而不是"修正"。

完整细节（含实测报文）见 [PROTOCOL.md](PROTOCOL.md)。

## 法律声明

这是一份为互操作与维修目的独立编写的干净实现——否则这些打印机将彻底报废。
项目不含官方应用的任何代码，本仓库也不分发 APK、其反编译源码或任何提取出的二进制。

商标归各自所有者。与咕咕机官方无关联、未获其背书。

## 许可

MIT，见 [LICENSE](LICENSE)。
