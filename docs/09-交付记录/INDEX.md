# 交付记录索引（REQ 台账）

> 每次 **T1–T3** 变更一个目录，T0 不建（commit 带 `[T0]`）。流程见 `docs/06-标准规范/00_交付流程总纲.md`。
> 机器读 `.active`（单行 REQ 编号）；人读下表。**已交付的 REQ 不删**，作为可复现的验收底稿。

| 编号 | 标题 | 档 | 阶段 | 开始 | 交付 | 主要 commit |
|:---|:---|:--:|:--:|:---|:---|:---|
| REQ-20261108-db-env-isolation | 开发/生产数据隔离（单库多 schema） | T2 | 已交付 | 2026-11-08 | 2026-11-08 | 57028b8 |
| REQ-20261108-script-dsn-unification | 脚本数据库连接统一（去除硬编码 DSN） | T1 | 已交付 | 2026-11-08 | 2026-11-08 | 0449ee9 |
| REQ-20261108-daily-sync-time-config | 日终流水线触发时间可配置 | T2 | 已交付 | 2026-11-08 | 2026-11-08 | daa9dba |
| REQ-20261108-daily-data-base | 日频数据底座补全（56 张表） | T2 | 已交付 | 2026-11-08 | 2026-11-08 | 9151a09…0adc22c |
| REQ-20261114-etf-premium-gate | ETF 折溢价门（跨市场避险） | T3 | **已关闭（前提证伪）** | 2026-11-14 | — | — |
| REQ-20261112-whipsaw | 震荡市反复鞭打：出场均线去抖 | T3 | **已关闭（判决实验未通过）** | 2026-11-12 | — | — |
| REQ-20261114-regime-debounce | 走弱期 regime 去抖（跨市场避险） | T3 | S1 待审批 | 2026-11-14 | — | — |
| REQ-20261114-highvol-moneyflow-select | 高波动选股：资金流因子 | T3 | S3 待审批 | 2026-11-14 | — | — |
| REQ-20261122-dev-list-prod-strategies | dev 环境只读展示生产策略 | T1 | **已关闭（前提不成立）** | 2026-11-22 | — | — |
| REQ-20261108-live-strategy-env-guard | Live 策略环境硬门 | T2 | 已交付 | 2026-11-08 | 2026-11-08 | `dd44b10` |
| REQ-20261108-sync-tiering | 日终/夜间同步分层 | T2 | 已交付 | 2026-11-08 | 2026-11-08 | `b1a202b` / `0c72bdb` / `cf1a787` |
| REQ-20261126-admission-gate | 1-2 上线门槛强制（T2-2） | T2 | 已交付 | 2026-11-26 | 2026-11-26 | `3072fe9` |
| REQ-20261126-regime-band-align | 8-2 regime gate band 口径收敛（T1-1） | T2 | 已交付 | 2026-11-26 | 2026-11-26 | `5da4c39` |
| REQ-20261126-regime-warmup | 8-3 组合回测 regime 基准预热 250 日（T1-2） | T1 | 已交付 | 2026-11-26 | 2026-11-26 | `28dcf29` |
| REQ-20261126-strategy-version-binding | 1-1 回测版本绑定（T2-1） | T2 | 已交付 | 2026-11-26 | 2026-11-26 | `7adea1d` |
| REQ-20261126-t23-sync-gate | 1-8 磁盘↔DB 巡检接门禁（T2-3） | T1 | 已交付 | 2026-11-26 | 2026-11-26 | `4eee0cb` |
| REQ-20261126-t24-review-gate | 1-5 独立复审记录进闸门（T2-4） | T2 | 已交付 | 2026-11-26 | 2026-11-27 | `e0c4e4d` |
| REQ-20261127-t221-admission-bypass | 1-2b 准入门的绕过面与透出（T2-2.1） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `8ce5b12` |
| REQ-20261127-t25-s1-capital | 1-6 二级实盘 S1 资金上限（T2-5） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `7410a68` |
| REQ-20261127-t26-health-degrade | 1-7 策略失效降级接 monitor（T2-6） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `99a95fc` |
| REQ-20261127-t27-optimizer-identity | 1-3 参数优化器身份绑定与口径统一（T2-7） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `3648935` |
| REQ-20261127-t31-alert-event-name | 5-1 风险告警事件名对齐（T3-1） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `8e76245` |
| REQ-20261127-t32-db-password-literal | 6-1 硬编码数据库口令兜底清理（T3-2） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `0c0b0db` |
| REQ-20261127-t33-pregate-gate | 5-7 组合回测/日终 pre_gate 失败可阻断（T3-3） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `4ad8024` |
| REQ-20261127-t41-factor-pit | 2-1 基本面因子 PIT（end_date→ann_date）（T4-1） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `38e565b` |
| REQ-20261127-t42-factor-meta-fail-visible | 2-6 因子元数据异常不再静默兜底（T4-2） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `d4c11aa` |
| REQ-20261127-t43-factor-registry | 2-7 因子补注册与命名规范（T4-3） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `fd1605d` |
| REQ-20261127-t44-ic-persist | 2-8 IC 证据落库（T4-4） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `6cae248` |
| REQ-20261127-t45-ternary-label | 3-3 标签三分类落进训练目标与模型契约（T4-5） | T3 | 已交付 | 2026-11-27 | 2026-11-27 | `b2117f5` |
| REQ-20261127-t46-model-registry | 3-1 模型加载走注册表并支持回滚（T4-6） | T3 | 已交付 | 2026-11-27 | 2026-11-27 | `4b05b87` |
| REQ-20261127-t51-cost-unify | 1-4 脚本与服务端回测成本口径统一（T5-1） | T1 | 已交付 | 2026-11-27 | 2026-11-27 | `d5b8636` |
| REQ-20261127-t52-research-correctness | 2-2/2-3/2-5 因子研究口径修正（T5-2） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `79f9034` |
| REQ-20261127-t53-training-pit | 3-2/3-4 训练侧前视修复与依赖声明（T5-3） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `9d5a279` |
| REQ-20261127-t54-risk-alert-wiring | 5-2/5-3/5-6 风控事件落库·微信 errcode·过期信号清理（T5-4） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `22103dd` |
| REQ-20261127-t61-regime-loud | 8-4 regime 判定升级（T6-1） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `27aead2` / `1666163` |
| REQ-20261127-t62-composite-weights | 8-1 组合权重口径公共化（T6-2） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `1adbda9` |
| REQ-20261127-t63-composite-risk | 8-6 组合层风控（总敞口/集中度/回撤熔断） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `3df139b` |
| REQ-20261127-t64-risk-parity | 8-5 风险平价混合（T6-4） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `6707052` |
| REQ-20261127-t65-clamp-events | 8-8/8-9 权重钳制与组合调仓事件（T6-5） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `c3194e8` |
| REQ-20261127-t74-run-log-path | strategy_runs.log_path 死字段落地 | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `25bdf50` |
| REQ-20261127-t83-t1-guard | P4 确认缓冲区历史重建路径补齐 signal_date（7-4 残余通道） | T2 | 已交付 | 2026-11-27 | 2026-11-27 | `01179e1` |
| REQ-20261127-t82-frozen-price | `7-3` 信号价冻结成因归因（只读，含 `17` 号「10 次」订正） | T1 | 已交付 | 2026-11-27 | 2026-11-28 | `ba8bd7a`（无代码改动，即本 REQ 的 docs commit） |
| REQ-20261128-t533-impute-align | 训练/推理缺失填充口径对齐（T5-3.3） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `8bff8ce` |
| REQ-20261128-t534-train-samples | 训练样本量与窗口剔除实测（T5-3.4） | T1 | 已交付 | 2026-11-28 | 2026-11-28 | `251c7f7` |
| REQ-20261128-t535-toml-baseline | 版本基线与 tomllib 测试依赖对齐（T5-3.5） | T2 | 已交付 | 2026-11-28 | 2026-11-29 | `c205ded` |
| REQ-20261129-t5351-py38-audit | Python 版本下限静态审计（T5-3.5.1） | T1 | 已交付 | 2026-11-29 | 2026-11-29 | `696b845` |
| REQ-20261129-t463-registry-lock | 模型注册表写锁（T4-6.3） | T2 | 已交付 | 2026-11-29 | 2026-11-29 | `6843a24` |
| REQ-20261129-t464-lock-timeout | 注册表锁超时的可诊断行为（T4-6.4） | T1 | 已交付 | 2026-11-29 | 2026-11-29 | `d91c1aa` |
| REQ-20261129-t322-db-password-secret | 数据库口令改用 SecretStr（T3-2.2） | T2 | 已交付 | 2026-11-29 | 2026-11-29 | `216605d` |
| REQ-20261129-t461-registry-per-strategy | 模型注册表按策略解析工件（T4-6.1） | T2 | 已交付 | 2026-11-29 | 2026-11-29 | `989a163` |
| REQ-20261129-t462-model-load-audit | 显式 model_path 加载落审计表（T4-6.2） | T2 | 已交付 | 2026-11-29 | 2026-11-29 | `27c5d79` |
| REQ-20261130-t644-lock-permission-retry | 注册表写锁 delete-pending 竞态（T4-6.4.2） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `0d87232` |
| REQ-20261130-t643-replace-retry | 注册表 save() 的 os.replace 替换重试（T4-6.4.3） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `483ee5f` |
| REQ-20261130-t644-registry-corrupt-fail-closed | 注册表坏档拒绝写（隔离而非整表覆盖，T4-6.4.4） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `d25a846` |
| REQ-20261130-t645-registry-replace-longhold | 注册表替换预算入参化 + 失败升 ERROR + CLI `--wait-replace`（T4-6.4.5） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `6d43141` |
| REQ-20261130-t646-budget-lock-linkage | 替换预算与等锁上限联动 + 单调钟 + `save()` 失败契约（T4-6.4.6） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `9f31c57` |
| REQ-20261130-t647-quarantine-retry | 隔离改名可重试 + 同秒序号避让 + 备份轮转（T4-6.4.7） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `49d82ea` |
| REQ-20261130-t648-registry-bom | BOM 开头的合法注册表不再被判坏档（T4-6.4.8） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `50a72c3` |
| REQ-20261130-t649-registry-tmp-unique | 替换失败后的临时文件不再被下次写入覆盖（T4-6.4.9） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `07d2b40` |
| REQ-20261130-t6410-cli-wait-replace-guard | CLI 参数组合与开关语义：--wait-replace 的适用面 + dest 名字回归断言 + 库层联动核对（T4-6.4.10） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `60e10d1` |
| REQ-20261130-t6419-wait-replace-dest-guard | dest 名字的运行期护栏：解析结果缺键即拒绝执行（T4-6.4.19） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `d9b817943293251d1dea69d21b83ceb628b7a5f9` |
| REQ-20261130-t6421-wait-replace-value-guard | wait-replace 取值运行期护栏：非法值判用法错误而非崩溃（T4-6.4.21） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `5b00abf` |
| REQ-20261130-t6422-main-argv-injection | main(argv=None) 注入：护栏的端到端证据（T4-6.4.22） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `32579fc` |
| REQ-20261130-t6420-modifier-scope | 修饰参数适用面：--target/--actor/--strategy 按动作校验（T4-6.4.20） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `c3abda2` |
| REQ-20261130-t6427-control-char-scan | 质量门增加控制字符扫描（T4-6.4.27） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `a16796f` |
| REQ-20261130-t6433-invisible-unicode | 质量门增加不可见 Unicode 扫描（零宽/双向/BOM 位置）（T4-6.4.33） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `a8ccc65` |
| REQ-20261130-t6425-argv-element-guard | argv 元素类型护栏：非 str 元素判用法错误而非崩溃（T4-6.4.25） | T2 | 已交付 | 2026-11-30 | 2026-11-30 | `241181f` |
| REQ-20261128-t451-retrain-observe | 真实重训与三分类分布观测（T4-5.1） | T1 | 已交付 | 2026-11-28 | 2026-11-28 | `3f85931` |
| REQ-20261128-t451-threshold-warn | 阈值扫描不可达时告警（T4-5.1.1） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `6d590d6` |
| REQ-20261128-t451-best-iteration | 记录 `best_iteration` 到工件与 summary（T4-5.1.2） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `568e3ab` |
| REQ-20261128-t451-auc-note | 双 AUC 宏平均表述加固（T4-5.1.3） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `19f76e2` |
| REQ-20261128-t451-registry-payload | 训练登记载荷补 best_iteration（T4-5.1.4） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `f44e2bd` |
| REQ-20261128-t451-model-complexity-ui | 前端训练结果页展示模型复杂度（T4-5.1.5） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `a54511d` |
| REQ-20261128-t4515-fallback | 结果页「树数」兜底分支收口（T4-5.1.5.1） | T1 | 已交付 | 2026-11-28 | 2026-11-28 | `ddec650` |
| REQ-20261128-t4515-train-result-type | 训练结果契约定型（TrainResult / summary 键集断言） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `26cb288` |
| REQ-20261128-t4131-macro-reason | 宏平均不可靠原因分级（T4-5.1.3.1） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `ac13ef0` |
| `REQ-20261128-t414-registry-legacy` | 登记表读取侧兼容历史条目（CLI 显示 best_iteration） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `f122246` |
| `REQ-20261128-t454-train-null` | 训练状态空值语义统一（进度/状态/错误文案） | T2 | 已交付 | 2026-11-28 | 2026-11-28 | `9a99949` |
| `REQ-20261128-t453-basetemp` | 修 admission 用例的仓外路径依赖 basetemp 位置 | T1 | 已交付 | 2026-11-28 | 2026-11-28 | `2938e60` |

## 用法

```bash
cd quant_server

# 1) 开新单（复制 5 份模板并设为当前）
.venv/Scripts/python.exe scripts/quality/check_delivery.py new market-temp --tier T1 --title 市场页温度计改版

# 2) 每次开工先问我在哪一步
.venv/Scripts/python.exe scripts/quality/check_delivery.py next

# 3) 机检（占位未清 / 缺章节 / AC 缺→ / 路径不存在 → FAIL）
.venv/Scripts/python.exe scripts/quality/check_delivery.py check

# 4) 机检通过后：出复核包 → 你审批（不审批不能进下一段）
.venv/Scripts/python.exe scripts/quality/check_delivery.py review
.venv/Scripts/python.exe scripts/quality/check_delivery.py approve S1 --yes --note "看过，OK"

# 5) 由 03-任务.md 推出范围白名单并发给 check_all
.venv/Scripts/python.exe scripts/quality/check_delivery.py scope --apply

# 6) 切换当前单 / 看全部
.venv/Scripts/python.exe scripts/quality/check_delivery.py use REQ-20261108-market-temp
.venv/Scripts/python.exe scripts/quality/check_delivery.py status
```

## 阶段与文件对应

> 每阶段两步：**机检 PASS** → **`approve <Sx>` 审批**；审批记录写在 `meta.json.approvals`，缺审批停在本段。
> 只能顺序审批（S2 未批不能批 S3）；机检不过不许审批；`approve` 必须带 `--yes`。

| 阶段 | 文件 | 缺失含义 |
|:--:|:---|:---|
| S1 需求澄清 | `01-需求.md` | 还没想清验收 |
| S2 设计 | `02-设计.md` | 还没定结构 |
| S3 任务拆分 | `03-任务.md` | 还没拆成可交付单元（**未声明范围不得改代码**） |
| S4 功能测试验证 | `04-验证.md` | 还没对照 AC 实测 |
| S5 代码评审 | `05-评审.md` | 还没独立复核（作者不自审） |
