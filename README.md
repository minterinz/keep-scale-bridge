# keep-scale-bridge

把**某一个型号**的蓝牙体脂秤（Keep S2，LeFu 贴牌）的称重与体成分，自动同步到
**Garmin Connect**，并配一个单页界面看全部。

目标很窄：家里这一台秤、这一个 Garmin 账号，称完自动进来，不用手动抄。
它不是通用体脂秤框架，也不承诺兼容别的型号。

> 状态：**0.1 alpha**，在本人一台机器 + 一台秤上跑通过，未做兼容性泛化。请先读
> [已知问题](#已知问题)。

---

## 它做什么

```
 [电子秤] --BLE广播--> [本程序] --HTTPS--> [Garmin Connect]
     │                    │
     │                    └── 解码阻抗 → 跑体成分算法 → CSV + 网页
     └── 广播里带体重；连接后收「测量完成」帧，里面是两段加密阻抗
```

三件事：

1. **监听**：常驻扫描蓝牙，秤一广播就连接、订阅通知，收满一帧就处理；
2. **解码**：把 6 字节加密载荷解成 50kHz / 100kHz 两个阻抗值，交给体成分算法算出
   体脂率、肌肉量、水分、BMR 等 15 个字段；
3. **写 Garmin**：按 Garmin 的字段口径写入，并记录已同步标记（幂等，不会重复写）。

附带：历史表格、手动补录、档案编辑、Garmin 账号登录（含 MFA）、开机自启脚本。

---

## 快速开始

### 1. 依赖

```
Python 3.11+
pip install -r requirements.txt
```

`requirements.txt`：`bleak`、`unicorn`、`pyelftools`、`garminconnect`、`curl-cffi`。

### 2. 准备体成分算法库（**重要，仓库里没有**）

体成分计算依赖厂商随客户端分发的原生库
`lib/arm64-v8a/libbhBodyComposition.so`（BestHealth 出品）。**它不属于本项目，
不能随仓库分发**，需要你自己准备（装过同款客户端的话，库就在它的安装目录里）：

```
copy "<客户端安装目录>\lib\arm64-v8a\libbhBodyComposition.so" lib\
```

详见 [docs/ALGORITHM.md](docs/ALGORITHM.md)。没有这个文件，程序会在启动时明确报错
而不是算错数。

### 3. 找到秤的蓝牙地址

秤只在你站上去时才广播。用任意蓝牙扫描工具（或本程序启动后的日志）拿到它的 MAC，
填进 `SCALE_MAC`：

```
SCALE_MAC=AA:BB:CC:DD:EE:FF
```

### 4. 起服务

```
python server.py
```

打开 <http://127.0.0.1:8787>。手机连同一 Wi-Fi 也能看。

### 5. （可选）写 Garmin

先在界面底部「Garmin 账号」里登录一次，令牌会存到 `data/tokens/`。之后称完自动写入；
关掉「称完自动同步」就只记录不写。

---

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `SCALE_MAC` | 空（必填） | 秤的蓝牙地址 |
| `HEIGHT_CM` | 170 | 身高，影响**全部**体成分结果 |
| `AGE` | 30 | 年龄 |
| `SEX` | 1 | **1=男，0=女**（算法库内部是 FEMALE=0 / MALE=1） |
| `PORT` | 8787 | 网页端口 |
| `AUTO_SYNC` | 1 | 1=称完自动写 Garmin |
| `GARMIN_TOKEN_DIR` | `./data/tokens` | 令牌目录；留空则完全不写 Garmin |
| `DATA_DIR` | `./data` | CSV、设置、令牌落盘位置 |

> 身高/年龄/性别这三项填错，体脂率会明显偏，务必按实际填。

---

## 三点真实存在的坑（部署前务必看）

1. **阻抗对接触极敏感**：同一人同一天，296Ω–842Ω 都出现过，体脂率随之在 29%–38%
   之间摆动。想稳定就：赤脚、脚底擦干、两只脚都踩在电极片上、读数稳定再下秤。
2. **太低或太高的阻抗会被判无效**：程序对 `<200Ω` 或 `>1200Ω` 直接标注原因并拒绝写入，
   不会拿一个明显错的载荷去算体成分。
3. **Garmin 的字段口径有两个陷阱**（已在本实现里规避，其他实现容易踩）：
   - `muscle_mass` 在 Garmin 界面上显示为「骨骼肌质量」，要送**骨骼肌**，不是总肌肉量；
   - `metabolic_age` 会被 Garmin 渲染成 `1.19e12 年` 这种乱码，本实现**不发**。

---

## 已知问题

- **只在一种秤上验证过**：Keep S2（LeFu 贴牌，型号 20230717）。其他固件/型号的帧格式
  可能不同，解码会失败（程序会标 `error`，不会写假数）。
- **骨量未实现**：算法输出结构里骨量字段未定位，Garmin 那一栏会空着。
- **代谢年龄不发**：见上，Garmin 会显示乱码。
- **必须常开才不漏数据**：程序不运行时称的那一次采不到；秤自身不存历史（已实测：秤没有
  网络出口，只在 BLE 广播里出现）。漏的只能手动补录（界面已提供，只填体重也可以）。
- **蓝牙与系统相关**：Windows / Linux 上基于 `bleak`，macOS 未验证。
- **开机自启脚本是 Windows 专用**（`install-autostart.cmd` 等），Linux 请自行用 systemd。
- 单页界面没有鉴权，默认只监听内网；**不要直接暴露到公网**。

---

## 参考与致谢

本项目站在这些已存在的东西上。协议部分是在本机上实测、逐条验证后整理出来的（验证方法
写在 [docs/PROTOCOL.md](docs/PROTOCOL.md) 每一节末尾）；体成分计算沿用厂商原生库的
实现，不自造公式。

| 来源 | 用在哪 |
|---|---|
| **Keep App（com.gotokeep.keep）** | 目标客户端；帧格式与 Garmin 字段口径的对照对象 |
| **BestHealth `libbhBodyComposition.so`** | 体成分算法本体（`BhTwoLegs240` / `Bh1EncodeImpedance`）。**版权归其作者，不在本仓库** |
| **LeFu（乐福）蓝牙秤协议** | 帧结构 `03 'S' tag len payload`、`V`/`S` 标签语义 |
| [bleak](https://github.com/hbldh/bleak) | 跨平台 BLE |
| [unicorn](https://github.com/unicorn-engine/unicorn) | 在非 arm64 机器上模拟执行 arm64 原生库 |
| [pyelftools](https://github.com/eliben/pyelftools) | 解析 .so 的段表，映射进模拟器 |
| [garminconnect](https://github.com/cyberjunky/python-garminconnect) | Garmin Connect 登录与体重/体成分上传 |

协议细节整理在 [docs/PROTOCOL.md](docs/PROTOCOL.md)，算法接入方式见
[docs/ALGORITHM.md](docs/ALGORITHM.md)。

---

## 同类项目

把体脂秤数据送去 Garmin 这件事，已经有不少现成实现，针对的是别的秤。列出来便于对照，
**顺序不代表参考关系**：

| 项目 | 覆盖的秤 | 做什么 |
|---|---|---|
| [Golden0Voyager/garmin-mcp-lite](https://github.com/Golden0Voyager/garmin-mcp-lite) | 小米体脂秤 | Garmin MCP 服务端，其中 `garmin_sync_weight` 从体脂秤拉数据写进 Garmin。**本项目最初的参照物**：同样的事、不同的秤 |
| [KristianP26/ble-scale-sync](https://github.com/KristianP26/ble-scale-sync) | Renpho / Xiaomi 等 20+ 款 | 通用 BLE 秤桥，同步到 Garmin、Strava、MQTT、InfluxDB、Webhook |
| [dckiller51/bodymiscale](https://github.com/dckiller51/bodymiscale) | 小米 Mi Scale 2 / S400 | Home Assistant 集成，由体重 + 阻抗算体成分 |
| [lswiderski/mi-scale-exporter](https://github.com/lswiderski/mi-scale-exporter) | 小米体成分秤 | 手机端导出并上传到 Garmin Connect |
| [eclat-shubh/Garmin-Body-Comp-Upload](https://github.com/eclat-shubh/Garmin-Body-Comp-Upload) | Renpho / 任意 CSV | 把体重与体脂上传到 Garmin |

本项目与它们的差别只有两点：**秤的型号**（Keep S2 / LeFu 贴牌）和**不依赖 Home Assistant / MCP 宿主**。
上面这些项目——包括本项目的参照物——都不会在 README 里写自己是怎么得出数据格式的；本项目同样只写设备表现与验证方法。
## 免责声明

- 只用于**你自己的设备和账号**。不要用它去读别人的数据。
- 体成分是生物电阻抗估算，**不是医疗设备**，绝对值不必当真，看趋势。
- 本仓库不含任何第三方二进制；文中提到的原生库版权归其作者，是否使用请自行判断。

## License

MIT（仅限本仓库代码）。第三方库与协议归属各自所有者。
