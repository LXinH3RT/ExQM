# OMML → LaTeX 的 TypeScript 对照实现

## 这不是运行时的一部分

这个文件**不被任何代码引用**，也不会进入构建产物。生产用的是
`scripts/omml2latex.py`（Python）。

它放在这里而不是 `apps/web/src/` 下，是因为后者会让读者误以为它是前端
运行时的一部分——事实上它在 `src/` 里躺了很久，**没有任何调用者**，
构建产物里也搜不到它，却没有任何类型检查或测试。

## 它已经和 Python 版偏离了

移植之后 Python 版继续演进，TS 版停在当时的状态。已知差异：

- **向量箭头**：Python 认 `U+20D7` 组合箭头（`omml2latex.py` 的 `ACC_CMD`），
  而 TS 只认字面 `→`。含向量箭头的公式在两边结果不同。
- **`m:sPre`（前置上下标）**：Python 已实现为 `_{sub}^{sup}{base}`，
  TS 仍按不支持处理。
- **几个修复函数**（`repair_bare_commands`、`reorder_coefficient_arrows`、
  `_declare_namespaces`）TS 版没有对应实现。

## 如果要重新启用它

先决定一件事：**是不是真的需要一份 TS 实现**。若只是为了「将来可能做
桌面端」，那么保持两份实现同步的成本会被长期低估——每次改 Python 版都要
记得改 TS 版，而没有任何机制保证两者一致。

真要做的话，最低要求：

1. 补 parity 测试：同一段 OMML 输入，Python 与 TS 输出必须逐字符相同；
2. 补齐上面列出的差异；
3. 加类型检查（`tsc --noEmit`）。

没有这三样，它只会继续腐烂，并且比不存在更糟——因为存在会让人以为它是对的。
