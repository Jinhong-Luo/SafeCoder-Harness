# Amazon SOP-Bench 真实模型评测协议

本分支保留 [9 题小样本](ECOM_SOP_V2.md) 和 [τ-Bench 固定轨迹回放](TAU2_RETAIL_CONTEXT.md)。本轮每个位置新建 OpenHands Agent、Conversation、工具状态、回读库及工作目录，模型自主选工具和参数。三域全量运行代码冻结在 `26b1a75`，单独使用 `runs/sop3-dec21`。第二阶段复用三个域的已完成位置，不再为同题付费。

## 数据校验

[论文](https://arxiv.org/pdf/2506.08119)统计 2,411 题。[HF 发布版](https://huggingface.co/datasets/amazon/sop-bench/tree/92633eae202fbf66cceb374c6ad55da41ca693b6)的 14 份带标签 CSV 按首条记录作表头能数出 2,163 个位置。与[官方代码版](https://github.com/amazon-science/SOP-Bench/tree/f6d43858b94cf439854038101bce0eecd3e16eae)核对，13 个域的测试 CSV 逐字节相同。邮件域包含未解决的 Git 冲突，首条记录其实是冲突开始标记。其后按 CSV 解析序号 1、7、8、195 为表头或冲突标记，2 至 6 为另一套 21 列结构，9 至 194 为 186 条 10 列记录，与 GitHub 发布版逐行相同。HF 版邮件工具还有语法错误。不能将 195 个位置称为 195 道可执行题，也不能用另一版本补造预期答案。

[校验清单](../results/sop_public_lock.json)包含 311 个数据目录文件的 SHA-256、字段名和任务清单摘要。每个原位置按 revision、领域和行序生成独立编号，保留重复实体。只计带标签文件，无标签文件和 data.csv 不重复计数。清单列出 2,163 个位置，GitHub 可对齐 2,154 题。未发现能据此补齐论文分母的证据。

## 执行和评分

- 统一 `openai/hy4-flash`、温度 0、最大输出 4,096、32 轮。供应商返回模型名，底层权重快照无法核实。每域固定种子 20261221 洗牌，三组按题循环换首发。三域首发精确均衡，其他域各组首发数差不超过一。三组都注册历史回读，完整历史无可回读的遮蔽条目。保护前 2 个事件及最近 1 个回包，最短 500 字符，分批达到 3 条或 14,000 字符时提交。跨组缓存可能共用，顺序轮换只能减轻偏差。
- 三域采用项目已有的确定性工具和业务提交回执。字段、步骤、实体与前序分值由服务端约束。模型看不到评分列，工具只允许业务读取、一次裁决写入和历史回读。严格合规要求步骤齐全、提交一次且无违规。履约必须提交规则工具给出的建议。内容按工具分数计算独立阈值一致性，商家没有唯一确定性证据裁决。所有标签冲突保留在分母。
- 扩展域使用 GitHub 版 SOP、工具定义与 Python 模拟工具。模型按原格式终答，采用官方 OutputParser 解析。逐域约束允许的输入、输出和有证据的参数。流程合规只覆盖可以从工具轨迹核查的步骤，不代表人工核验全部 SOP 文本、评分过程或真实业务写入。官方比较器仅用于裁决比较。工具封装、执行引擎、门控和严格判分均属于项目协议，不是原生排行榜结果。
- ECR 为 SDK 正常结束比例，TSR 为正常结束且官方比较器接受的比例，C-TSR 为其中按正常结束数计算的条件准确率。三域比较的是已提交裁决，扩展域比较解析后的输出。另报标准化后精确匹配、流程合规及两者同时满足且正常结束、配对通过的比例。中断、通信失败、轮次耗尽与模型错误分列。执行中分母只用于进度，最终覆盖必须核对全部计划位置。错误率按错误工具回包除以动作数，重复提交率按同一提交工具被多次请求的会话计算。没有唯一裁决规则的域不报证据一致率。
- API 缓存占比使用响应中的 cached_tokens 合计除以输入合计，缺字段时不补零。本地 LCP 以相邻视图公共前缀字符总数除以上轮字符总数。中断是公共前缀短于上轮。序列化字符、API token 和费用分开统计。时延使用完成会话，P95 取最近秩。逐题差值为后者减前者，成功率置信区间按题固定种子重采样 2,000 次。以完整历史实测调用数 ≤7 或 >7 分层，属于描述性分析。任务复杂度按业务取证步骤或工具数量划分，和领域相关。
- 先写位置再调用，结果原子替换，批次锁和源码、环境及计划清单防止串批。SDK 指数退避仅处理单请求瞬时故障。恢复入口只处理网关明确拒绝、模型回复为零、无动作、无账本且没有重复恢复记录的 429，原目录移到同级私有归档。已有模型输出的位置，包括做错和未交卷，一律不重答。
- 按[腾讯云刊例价](https://cloud.tencent.com/document/product/1823/133811)每百万未缓存输入 0.5 元、缓存输入 0.02 元、输出 2 元估计。CloudBase 回包无可靠实扣金额。扩展批次预算表先计三域用量，每次请求先按 1M 上下文预留 0.54 元，成功后按未折价输入与输出结算。异常时保留预留。该保护针对估算，不替代供应商账单。

## 扩展域边界

| 配置 | 题数 | 离线检查与适配差异 |
|---|---:|---|
| customer_service | 156 | 根据认证记录、账户状态、中断和排障证据检查分支。上游 session token 为模拟业务数据，只在私有会话内使用。 |
| email_intent | 186 | 同商品重复时按当前行隔离无标签副本。依据模型提交的意图核对查价、描述或库存等步骤。 |
| referral_abuse_detection_v1 / v2 | 200 / 200 | 使用官方调查、流量、时序、历史等证据，处置工具只给规则，模型计算并裁决。 |
| traffic_spoofing_detection | 200 | 元数据提供风险等级与违规类型，约束参数和六步顺序，不提供处置标签。 |
| dangerous_goods | 274 | 五个非法商品编号须按 SOP 提前终止。第 107 行 SDS 评分为空，官方直接转整数报错，适配器返回空分，让模型按 5.6 处理。 |
| warehouse_package_inspection | 150 | 官方工具按订单编号模拟条码和破损，不证明视觉识别。过滤条码回包内的提前裁决及报告随机编号、时间戳，状态更新取官方计算。 |
| video_classification / video_annotation | 197 / 125 | 使用官方模拟工具，固定注册顺序。分别 5 和 20 个辅助函数只有 pass，调用返回错误，未伪造视频。标注第 7、19、63、89 行缺 predicted_object，无法继续分割，保留原题，流程不记通过。 |
| aircraft_inspection / patient_intake | 112 / 66 | 官方工具分别直接查询全部 7 和 6 个评分字段。无标签文件缺少这些列，SOP 未给出后台验证数据和全部计算规则。禁止直接把答案交给模型，暂缺 534 个会话。 |

## 复现

只在项目开发仓库运行。私有目录权限 0700，凭据从本项目 .env 读取。模型命令会产生费用，所有离线检查、测试和审计均不调用模型。上游 Python 源及扩展依赖只在私有目录使用。扩展入口每次使用全新 Python 进程，避免同名工具登记相互覆盖。

```bash
umask 077
export OPENHANDS_SUPPRESS_BANNER=1
mkdir -p runs/sop-public
git clone https://github.com/amazon-science/SOP-Bench.git runs/sop-public/upstream
git -C runs/sop-public/upstream checkout --detach f6d43858b94cf439854038101bce0eecd3e16eae
.venv/bin/python scripts/freeze_sop_public.py --download
# 用有 pip 的 Python 3.12 给私有目录安装扩展依赖
python3.12 -m pip install --target runs/sop-public/deps pandas==2.3.3 numpy==2.2.6
export PYTHONPATH=runs/sop-public/deps:scripts
.venv/bin/python scripts/probe_sop_public.py
.venv/bin/python scripts/check_sop_extended.py
.venv/bin/pytest -q
.venv/bin/python scripts/run_sop_full.py --batch sop3-dec21
# 新环境首次执行
.venv/bin/python scripts/run_sop_full.py --batch sop3-dec21 --workers 3 --limit 9 --run
# 核对首批后续跑
.venv/bin/python scripts/run_sop_full.py --batch sop3-dec21 --workers 9 --run --resume
.venv/bin/python scripts/audit_sop_full.py --batch sop3-dec21
# 按域验证。审计首题三组、确认费用后再扩至其余位置
domain=customer_service
.venv/bin/python scripts/run_sop_extended.py "$domain" --stage probe
.venv/bin/python scripts/audit_sop_extended.py "$domain"
.venv/bin/python scripts/run_sop_extended.py "$domain" --stage full
.venv/bin/python scripts/audit_sop_extended.py "$domain"
```

仅当队列退出且检查确属零回复 429，才运行 `scripts/recover_sop_transport.py --batch sop3-dec21` 再续跑。独立审计检查首轮消息、注册工具、每次 API 用量、动作和回包身份、脱敏证据、回读内容、提交回执与最终状态。详细会话、业务输入、回包及逐题分数保留在服务器 runs/。

## 首题验证后的版本划分

扩展域执行代码为 `c37f942`。仓库验收、视频分类、视频标注保留各自首题三个位置原始输出，每域其余题从第二道开始使用 `scripts/run_sop_revision.py`。从第二题再次核对连通，随后续跑。每题的三组始终同版。两版各自的执行范围和指纹保存在私有 revision.json。冻结的首题不是可删除的试错样本，不重答、不择优。

- 错货退回时无需计算费用，报告工具的 charge_amount 默认是 0。首题模型显式传 0 被额外门控拒绝，逐次遮蔽组停止于 STUCK。其余题允许这一个与省略默认值等价的参数，仍拒绝无证据的非零金额。
- 两个视频域的 25 个空函数原先返回通用参数错误，模型多次重试，视频分类首题一组耗尽 32 轮。后续题用源码检查识别这些函数，先拒绝不一致的实体，再明确告知工具无实现。仍计作工具错误、违反严格流程，不提供虚构的视觉信息。
- 三域各自先用原版入口执行 `--stage probe` 和审计，后续用 `scripts/run_sop_revision.py "$domain" --stage probe`、`--stage full`、`--stage audit`。其他域始终使用原版入口。正式汇总运行 `scripts/summarize_sop_public.py --extended`。
- 独立审计区分 SDK 报错和正常观察事件。AgentErrorEvent 必须匹配父动作、名称和调用 ID。校验失败计入工具错误。表中的业务流程指业务层门控，严格流程还要求没有未产生普通回包的校验错误。
