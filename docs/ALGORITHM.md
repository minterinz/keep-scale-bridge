# 体成分算法是怎么接进来的

## 为什么需要那个 .so

体成分（体脂率、肌肉量、水分、BMR……）不是简单公式，客户端同样调用厂商原生库：
`com.besthealth.bhBodyComposition.BhTwoLegs240.getBodyComposition()` 是 `native` 方法。

没有它，只能拿到体重和两个阻抗值，算不出体成分。

## 它不在本仓库

`libbhBodyComposition.so` 是 BestHealth 的版权代码，**本仓库不分发**。它随客户端一起
安装，位于客户端的安装目录下（`lib/arm64-v8a/`），复制一份到本仓库的 `lib/` 即可：

```bash
cp "<客户端安装目录>/lib/arm64-v8a/libbhBodyComposition.so" lib/
```

文件应为 18,184 字节左右，`file` 显示为 `ELF 64-bit LSB shared object, ARM aarch64`。

放到 `lib/libbhBodyComposition.so`，程序启动时若找不到会直接报错退出（而不是算错数）。

## 在 x86 机器上怎么跑 arm64 的库

用 [Unicorn](https://github.com/unicorn-engine/unicorn) 做指令级模拟执行：

1. `pyelftools` 读 `PT_LOAD` 段，把每个段按 `p_vaddr` 映射进模拟器（按 4 KB 对齐）；
2. 映射一块栈、一块输入结构体、一块输出缓冲；
3. 找到导出函数的入口 `BhGetBodyComposition_TwoLegs240`（本样本偏移 `0x8D4`，
   换版本要重新找）；
4. 把 `LR` 指到一个"返回哨兵"地址，`X0`=输入、`X1`=输出，然后 `emu_start`；
5. 用 `UC_HOOK_CODE` 监听 PC 落到哨兵区就 `emu_stop()`。

```python
uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
# 映射段、栈、结构体……见 server.py 的 BodyComp 类
uc.reg_write(UC_ARM64_REG_LR, RET_MAGIC)
uc.reg_write(UC_ARM64_REG_X0, STRUCT)
uc.reg_write(UC_ARM64_REG_X1, OUT)
uc.emu_start(FN, RET_MAGIC, timeout=20_000_000)
```

一次调用约 2 ms。

## 怎么确认自己接对了

跑完拿输出做一次恒等式校验：

```
体脂 kg + 去脂体重 kg  ==  输入体重（×0.1 精度内）
```

这个关系在每个样本上都严格成立。对不上说明结构体布局或字段偏移错了。

再退一步的粗略校验：`BMI ≈ 体重 / 身高²`。

## 输入输出字段表

见 [PROTOCOL.md](PROTOCOL.md) 第 5、6 节。

## 其他可选路子

- 在 arm64 Linux（树莓派、ARM 服务器）上可以直接 `dlopen` 调用，不需要模拟；
- 也可以把整个算法换成公开的 BIA 估算公式，但结果和 App 会有差异，
  本仓库不这么做——保持与 App 一致更有意义。
