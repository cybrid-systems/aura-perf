# aura-perf 的特有能力

aura-perf 是给 agent 用的优化运行时。剖析和调优是 workspace 里的程序，不是给人看的性能工具。调用方不看火焰图、不读一段塞进 prompt 的 perf 文本、也不在网页上点批准。Agent 调用的是返回 Aura 值的原语；专家要加约束时，写的是同一套 EDSL，进同一条 worldline 和同一份审计。

对比基线是：通用 coding agent，把外部 profiler 的文本贴进 prompt，再用外层脚本一轮轮改文件。那种循环里，证据不是可查询的值，mutation 没有类型门和精确回滚，反馈不能做差分或归因，harness 是冻住的 prompt，长 horizon 容易停在局部最优。下面每条能力都是这条基线做不到、或做不干净、而把过程放进 Aura workspace 才成立的。

状态分三种：已实现（本仓库示例跑过）、部分（原语在，闭环还没盖全）、未开始。

## 已实现，本轮在跑

### 0. 目标是自己给的

spec 是目标项目和运行时之间的那份约定，运行时按它工作：

| spec 键 | 意思 | 缺省 |
|---|---|---|
| `seed-path` | 目标程序的源码（seed 装进 workspace） | 无 |
| `kernel` | 被测量的那个 define 的名字 | `target` |
| `target` | null 候选 rebind 的 define | `bench-kernel` |
| `call` | 被计时的 kernel：`(call inputs)` | 无 |
| `inputs` | `(n -> inputs)` | `perf:range` |
| `oracle` | `(inputs -> expected)` | `perf:sum-ref` |
| `check-inputs` | checksum 用的那几组输入（列表或过程） | sum-scan 的几组 |
| `regions-fn` | 要计时的 define 和它们的 stack。regions 要覆盖 kernel self 的主要 callee：workload 根的 self（根的计时减去已计时 callee）超过根的 40% 且是最大时钟节点时，矿工报 `untimed-callee-dominant`，hot-node 是根本身，不归因给已计时兄弟（aura-perf#36） | 无 |
| `profile-command` | 一个 child 打印所有 region 的命令（每行 `region <name> ms <n> calls <n> stack <a>|<b>`）；有它就不为每个 region 起进程 | 无 |
| `catalog` | 候选：id、target、genome、thought；或 `genomes` 一组 `(target, genome)`（也接受 target → genome 的 hash），一条候选一次改多个 define | 无 |
| `intend` | 最低加速、checksum、预算、protected | 无 |
| `headroom` | 跑不跑天花板探针；`#f` 关闭 | `#t` |
| `headroom-max` | 一次最多探几个热点位点 | 6 |
| `headroom-stub` / `headroom-stubs` | 替换位点的表达式（全局或 target → 表达式） | `"0"` |
| `headroom-order` | 候选按上限从高到低排（未知的留在后面） | `#t` |
| `headroom-min-pct` | 上限低于这个百分比的候选不进这一轮 | 无（不过滤） |
| `headroom-forget-pct` | 上限低于这个百分比的位点写进负例记忆，下次不再探 | 5 |
| `genes` | 策略基因 | 无 |
| `count-defines` | 要不要每条 worldline 的树（`#t` 或 define 名字的列表） | `#f` |
| `null-genome` | null 候选的源码（目标 rebind 成自己）；目标的 define 不在 seed 里时用 | 从 seed 的文本里取 |
| `null-genomes` | 别的 define 的 null 源码：target → 源码的表。catalog 里每条候选可以 rebind 另一条 define，那条 define 的 null 才是它的参照物 | 从 seed 的文本里取 |
| `null-genome-fn` | 别的 define 的 null 源码：`(target -> 源码)` 的过程 | 无 |
| `label` | 报告第一行的名字 | `sum-scan` |
| `worker` | 跑一个候选的子进程脚本 | `examples/sum-scan/worker.aura` |
| `llm` | 模型提议者的选项：`budget`（一次运行 trial 几条模型候选）、`max-tokens`、`timeout`（秒）、`chat`。密钥、端点和模型来自环境（`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`） | `budget` 2、`max-tokens` 8192、`timeout` 120、std/llm 的 `llm:chat` |

### 1. 证据是可查询的值，策略直接调用

Agent 不接收报告。一次采集得到一个 profile 值，里面有 `cct`（调用上下文树）、`hotspots`、`counters`。树节点是**被优化程序的 define**，字段是 `inclusive-ms` / `exclusive-ms`（这里来自该 define 工作负载的 `perf stat` task-clock）、`calls`、`stack`、`page-faults`。没有像素宽度。

策略代码自己调用：

- `(perf:mine profile)` → `class`、`hot-node`、`site`、`prefix`、`hypotheses`
- `(perf:hot-child profile)` → task-clock 最高的可比较 callee
- `(perf:cct-hot-prefix cct)`、`(perf:cct-actionable cct threshold protected)`、`(perf:cct-delta before after)`

`perf-strategy` 是 workspace 里的 define。它从 `ctx` 取出 `mine` 和 `profile`，调用矿工，再决定 catalog 顺序。host 不把「热点名叫 k-ref」写死进策略；策略不查询，就看不到 `repeated-index-walk`，也就不会排出会失败的候选。

度量：策略返回的 `class` / `hot-node` / `prefix` 必须和 perf 行一致；关 perf 时退回 region timer，同一条查询路径仍返回一个 child。

依赖：workspace `define`、`perf stat` 进 Aura hash、策略 `mutate:rebind`。

### 2. 调用上下文树对齐到可 rebind 的 define

人从火焰图读出「宽的是热点」。Agent 需要的是：热栈帧就是下一步可以安全 mutation 的那个 define。

本轮的树是目标程序自己的调用关系，不是解释器 C++ 符号，也不是源文件行号：

- 前缀 `bench-kernel > k-ref`：热叶子是 `k-ref`（反复 `list-ref`）
- 可行动位点是它的可变祖先 `bench-kernel`。叶子在专家的 protected 列表里，不能 rebind
- `(perf:cct-actionable … '(k-ref k-length))` 只留下 `bench-kernel`

下一步是对这个位点 trial 一条 genome，不是生成补丁说明。

度量：`perf:mine` 的 `hot-node` 与 `site` 分开；protected 叶子不会进入 trial。

依赖：CCT 值、专家 intend 里的 `protected`、`mutate:rebind` 的 target。

### 3. 自动矿工 + 可执行假设

矿工不做 exclusive 排序然后交出一个函数名。`repeated-index-walk` 的判定是结构的：热叶子（热前缀的最后一个 define）比它**同一个父节点下的兄弟加起来**还贵 `ratio` 倍。名字不在这条规则里：sum-scan 的例子恰好是 `k-ref` 和 `k-length` 并排，别的目标是它自己的 define 和它自己的兄弟。`protected` 也来自 spec，不写死。

region-timer 下还有一条覆盖检查（aura-perf#36）：workload 根（深度 1、下面有已计时 callee 的节点）的 self = 根的计时 − 直接 callee 的计时之和。self 是树里最大的时钟节点、且超过根的 `untimed-self-pct`（默认 40，gene 可调）时，class 是 `untimed-callee-dominant`，hot-node 和 site 都是根：时间主体在**没被计时的 callee** 里，把它归因给某个已计时兄弟会让负例记忆记错键。报告写 `untimed-callee-dominant root=… self-ms=… self-pct=…`，提示 regions 缺少覆盖。

分类对应一组**可 trial 的假设**。运行时的假设表就是 spec 的 `catalog`：每条有 id、位点（`site` 或 `target`）、预期 `expect`、要动的计数器 `counter`；class 只决定顺序。没有 `catalog` 的 profile 才回退到内置的 sum-scan 表。下面这组是 sum-scan 的 catalog：

| id | 位点 | 预期 |
|---|---|---|
| `specialize-k-ref` | `k-ref` | 保护边界拒绝，不 trial |
| `wrong-scale` | `bench-kernel` | checksum 失败 |
| `redundant-pass` | `bench-kernel` | 正确但 task-clock 不降 |
| `linear-scan` | `bench-kernel` | task-clock 下降 |

LLM proposer 已经接上模型（13）：它的候选就是上面这张表里的一条 catalog 条目，由同一道门判，不是一段建议。外部目标只要在自己的 catalog 条目上写 `expect` / `counter`，矿工的假设、gene 的 order waste 和报告读的就是目标自己的表，不是 sum-scan 的四个 id。

度量：一次运行里至少一条假设被拒绝、一条 checksum 失败、一条无加速、一条 KEEP，且 KEEP 后的 CCT 差分方向和 `expect` 一致。

依赖：规则 catalog、`perf:split-protected`、`orch:parallel` + `evo:trial`、held-out 门。

### 4. 全自动调优

`(perf:autotune spec)` 是唯一入口。调用方给出 intend（最低加速、checksum、预算、protected）和目标程序，不再逐步推。运行时自己挖、提议、并行 trial、KEEP 或 ROLLBACK、再采一棵树，直到 intend 成立或候选耗尽。

intend 本身是 hash，不是 prompt 里的愿望：

```
(hash "min-faster-pct" 10 "checksum" #t "budget" 4
      "protected" (list "k-ref" "k-length"))
```

停止条件写在这份值里。`intend-met` 由 held-out 中位时间算，不由模型声称。预算是实际 launch 的 trial 数。

候选自己失败（结果不对、更慢）是候选的 ROLLBACK，一轮接着走下一轮；只有 trial 本身没跑完（worker 崩了、超时、隔离不住）才是这一轮的 `trial-infrastructure`。Aura #5255 起，checksum 不过的 trial 状态是 `infeasible`：它量过了，结论是候选违反了约束，运行时按前一种读。

和 PerfAgent 一类外层脚本的差别：没有第二套 Python 循环在「人盯着」推下一轮。策略顺序、保护边界、门限都在这次进程的 workspace 和 spec 里，审计能回溯。

度量：`intend-met`、`budget-used`、`decisions KEEP/ROLLBACK`、held-out 前后中位。结论行把两次中位、样本数和极差写在比值后面，例如 `speedup-x=81.25 (325ms->4ms n=5 spread=120->0ms)`。进程退出码跟 `intend-met` 一致：成立是 0，不成立非 0。

依赖：`evo:trial`、`ast:snapshot` / `ast:restore`、`mutate:rebind`、`evo:record!`。

### 5. KEEP 之后立刻再采一棵树

KEEP 不重启 agent。同一个进程里：

- held-out 计时在 live 的 `bench-kernel` 上重跑（定义已经被 `eval-current` 换成线性扫描）
- `perf stat -p <本进程>` 在 KEEP 之后再罩一次这三次调用，得到 `perf-live-after-task-clock-ms`
- 对**同一个目标程序**的 linear 形态再跑一次 `perf stat`，和 KEEP 前的 `bench-kernel` 节点做 `(perf:cct-delta before after)`

差分是下一轮策略的输入，不是两张红蓝图。本轮示例在假设被确认后停止（intend 已满足）。热前缀 `k-ref` 从后树上消失，`bench-kernel` 的 task-clock 下降，才打印 `hypothesis-confirmed`。

度量：`cct-delta` 的 `delta-ms` 为负，且 live task-clock 下降。region timer 的 `perf:delta` 同时留下 define 级毫秒差，两套数不要混成一个单位。没有 perf 时不打印 live task-clock，改由 worldline 查询打印 `hypothesis-confirmed`。

依赖：hot-update（`mutate:rebind` + `eval-current`）、同一 PID 上的 `perf stat`（二进制可用时）、CCT 差分。

### 6. 专家用 EDSL 加约束，不看图审批

默认无人值守。需要领域判断时，专家写的是可执行规范，和自动调优读同一份值：

- `protected`：这些 define 不能 trial。`specialize-k-ref` 会被 `expert-refuse`，并记一条 ROLLBACK / `protected-define`，不消耗正确性预算之外的评测（它不进 worldline trial）
- `min-faster-pct` 和 checksum 是门，策略改不掉
- catalog 和 `perf-strategy` 的顺序本身是 workspace 代码，失败后被 `mutate:rebind` 改成只留还没失败的假设，失败则 `ast:restore`

没有审批网页。专家若要手试一条思路，用同一套 `evo:trial` 即可，结果进同一条 `AURA_EVO_LOG`。边界拒绝是已经跑过的那一步。intend 和策略基因在 `examples/sum-scan/policy.aura`，改完执行 `aura-perf recheck`。

度量：`expert-refuse` 行出现，且随后的 trial 名单里没有该 id。

### 7. 每个 worldline 一棵 CCT

Trial 子进程在 checksum 通过之后，量出那条 worldline 的树。**树优先由目标程序自己量**：seed 可以定义 `(perf-worldline-measure kernel xs)`，它知道自己的 define 的元数，所以能装上计数器、跑一次 kernel、把每个 define 的调用次数和毫秒连同它自己的 stack 报回来。运行时只补上根（它量的那个 kernel）并建树。spec 用 `count-defines` 决定要不要这张树，也可以点名要哪些 define（`#t` = seed 报的全部）。

目标没写 `perf-worldline-measure` 时，运行时生成同样的探针（`lib/perf/probe.aura`）：从 seed 的顶层 define 里取过程名（`count-names` 点名时只用那几条），用一次 `eval` 装上一组 `set!` 包装（`set!` 改的是候选 rebind 之后的当前值），跑一次 kernel，读回调用次数、self-ms 和自己的 stack，再把每个绑定恢复。kernel 本身不包，根由运行时补；非过程绑定跳过。这是 Aura 的 workspace 自己在当探针：没有 perf 二进制、没有 PMU、没有第二次进程。报告里 `cct-source=target` 表示目标自己量的，`cct-source=auto-probe` 表示运行时生成的；`measured=0` 仍是「这条 worldline 没有树」。

自动探针的毫秒是 `monotonic-ms`，调用次数精确、self-ms 是毫秒分辨率；包装本身给每次调用加一帧和一次 apply，所以绝对毫秒偏大。读法是树形、调用次数和相对份额，不是把自动探针的毫秒当 perf 的 task-clock。目标自己写的测量仍然优先，因为它知道自己的元数和哪些 define 属于树。

父进程调用 `(perf:cct-worldline-query before after prefix)`，得到 `prefix-removed`、`cost-moved`、`moved-to`。`(perf:cct-cleared …)` 回答「哪次 mutation 去掉了同一条热前缀，且没有把代价挪到别的 define」。差分摘要写进该候选的 `evo:record!` evidence（`cct-delta`）。KEEP 之后若 `perf:should-continue?` 为真，用新树再 `perf:mine`；示例里线性扫描是 `continue 0`。

度量：`cleared` 行点名候选；`worldline` 行给出 measured / prefix-removed / cost-moved / cct-source。空树是 `measured=0`，不算「前缀被删掉」。目标自己的测量和自动探针都没有产出时，报告如实写 `measured=0`。

### 8. 负例按位点 + profile 指纹，跨次累积

`(perf:neg-remember mem class hot idea reason [profile-fp])` 记下失败的想法。`(perf:neg-blocked? …)` 在同一热点上拒绝原样重提；热点变了，同一 id 可以再提。`perf:round-candidates` 会过滤，并打印 `negative-skip`。这和「从 order 里删掉 id」同时存在，过滤才是按热点的那一层。

负例**跨次**累积：跑完写在 `<out-dir>/memory.json`（spec 可以用 `memory-path` 换位置），
下一次跑先读回来。于是第二次跑同一个目标，不再把预算花在已经失败过的想法上：
`memory-loaded 3`，`negative-skip wrong-scale`、`negative-skip redundant-pass`，
`budget-used` 从 3 降到 1，结论不变。

键是**位点**（热叶子）、想法和 **profile 指纹**（`perf:profile-fingerprint`：CCT 全部节点名排序后逗号连接，即这次量到的 region 集合），不是 class。class 是矿工的结果，会跟着机器的噪声动：同一个目标两次跑可能被分成不同的 class，按 class 记的负例就漏了。记录里仍然留着当时的 class，报告里看得到。

指纹让 regions 变化时旧记录不盲 skip（aura-perf#36）：spec 的 regions 改了（比如补上 `step`），hot-node 的归因基础就变了，旧指纹下的失败不是新热点的证据，候选可以重试。旧 memory.json 里没有指纹的记录按空指纹处理，仍然匹配，跨次记忆不作废。`headroom-no-room` 记录同样按指纹匹配。

### 9. 策略基因走同一条 KEEP / ROLLBACK

分类比（默认 2）、`actionable-ms`、catalog 顺序是基因。`(perf:select-gene profile genes seal)` 逐个给 KEEP 或 ROLLBACK：`intend-bypass`、`misclassify`、`no-actionable-site`、`no-signal`、`empty-order`，胜者才 `mutate:rebind` `perf-strategy`。输家不改 live 定义。基因不能把 checksum 关掉、不能把最低加速调低、不能缩短 protected。

### 10. intend 是门，不是提示

`(perf:intend-seal spec)` 取出 checksum、`min-faster-pct`、protected、budget。试验用的百分比是 seal 和 spec 里更严的那个。`force-keep` 不参与 `perf:accept?`。预算是实际 launch 的 kernel trial 数，基因判定不占这份预算。

intend 还可以带一个**按位点的地板** `site-min-faster-pct`。候选改的是一个 define，
它能赢的是那个 define 拥有的一小片；整个目标的地板会把「改对了地方」判成「没赢」。
位点的两段时间都来自 worldline 树：基线那棵和候选那棵，所以两边是同一种量。候选
catalog 条目可以写 `site`（默认是它 rebind 的那个 define）：改一个谓词的候选，赢的
是调用方的时间。报告里有一行 `site <name> base-ms=… cand-ms=… floor-pct=…`。

held-out 中位是 0 ms 也算数：候选比计时器的分辨率还快时，参照物大于 0 它就是过了地板的加速。以前 `perf:speedup-ok?` 把 0 当成没有读数，最快的改写（把列表直接交给 `apply +`）反而按 `no-speedup` 打回。参照物是 0 时没有可比的，仍是 `no-speedup`。这时结论行的 `speedup-x` 是 `na`，括号里照旧是两次中位。

### 10b. checksum 比的是同一个程序

子进程把 job 当 JSON 读 ✗，而 JSON 不保留「读回来变成整数」的浮点（5.0 变成 5 ✗）。
父进程在自己的输入上算期望值 ✗、子进程在 JSON 那个输入上算结果 ✗ —— 两边其实是两个
程序 ✗。现在输入先走一遍同样的 round trip ✓，期望值再算 ✓，两边是同一个值 ✓。

### 10c. 一个候选是一组改动

catalog 条目可以带 `genomes`：一组 `(target, genome)`，或 target → genome 的 hash。运行时把每条候选归一成 `mutations`，之后再没有「单 target」和「多 target」两条路：

- **一个 worldline 应用整组。** worker 先按 `null-mutations` 把每个 target rebind 成它自己的函数体、量一次 base；再把整组 candidate 依次 `mutate:rebind`，最后只 `eval-current` 一次。任何一条 rebind 失败，整条 worldline 回滚，不会留下半组改动。
- **参照物是同一组。** 候选的 `null-heldout-ms` 是「所有 target 都 rebind 成自己」的那次测量，和候选付同一笔 rebind 税；`ref-target=bench-kernel+k-ref` 写在候选行上。
- **类型门逐条 dry-run。** `(mutate :check)` 对每条 mutation 各跑一次；跨 mutation 的签名变化仍由 trial 里的 `mutate:rebind` 做最后 typecheck。
- **protected 检查组。** 组里任何一个 target 在 protected 列表里，整条候选 `expert-refuse`，不会只改一半。
- **位点地板按组求和。** `site` 默认是组里每个 target；报告写 `site bench-kernel+k-ref base-ms=… cand-ms=…`。base 树缺一个位点是没有量到（floor 不成立），候选树缺一个位点是候选不再调用它（算 0），所以「把热叶子整个删掉」这种组不会因为位点消失而失败。
- **引用检查按组。** 组里任何一个 target 没有可 rebind 的 null 体，整条候选 `reference-missing`，不会拿别的 target 的 null 凑参照。

### 10d. 天花板探针

在花钱试候选之前，先量「这个位点最多能赢多少」。headroom job 不是候选：它在自己的 worldline 里把某个 define 的**当前绑定**用 `set!` 换成一个便宜的 varargs stub（默认 `(lambda args 0)`），跑一次 kernel，再恢复绑定；和同批次的 fresh baseline child 比较，差值就是上限。

- **不改 live，也不进 gate。** 探针是诊断，不占 intend 的预算，不 KEEP，不写负例。
- **报每个位点。** `site-headroom k-ref base-ms=… free-ms=… headroom-pct=…`；stub 让 kernel 抛错时写 `site-headroom-unavailable <site> reason=…`，不把 0 ms 当赢。
- **报每个候选的上限。** 候选行的 `headroom-pct` 是它改的位点（组候选是各位点之和）的上限，分母是探针自己的 baseline；它回答「这个方向最多值多少」，不是「这个候选一定赢」。
- **内核和 protected 不探。** 默认排除 kernel（把 kernel 换成 stub 永远是 100%）和 intend 的 protected 位点。
- **上限进策略。** 有探针的候选按 `headroom-pct` 从高到低排（未知的留在后面；`headroom-order #f` 关掉）；`headroom-min-pct N` 让上限低于 N% 的候选直接不进这一轮，报告写 `headroom-skip <id> headroom-pct=… floor-pct=…`，不占预算。
- 探针数量由 `headroom-max` 限制（默认 6）；`headroom #f` 关闭；`headroom-stub` / `headroom-stubs` 换 stub 表达式。
- **没余量的位点跨次记住。** 上限低于 `headroom-forget-pct`（默认 5）的位点写一条 `headroom-no-room` 负例；下一次跑先读 memory，报告 `headroom-remembered <site>`，不再为它起探针 child。

### 10e. 门把三段时间拆开

每个候选的 held-out 现在写清三段：un-rebound baseline（raw）、null candidate（target rebind 成自己的函数体）、candidate。报告一条：

```
split linear-scan raw-ms=245 null-ms=857 cand-ms=9 mutation-effect-ms=-848 rebind-tax-ms=612
```

- `mutation-effect-ms = cand − null`：候选自己的效果（负数才是快）。
- `rebind-tax-ms = null − raw`：一次 rebind 本身让这段代码变慢多少；它和候选改了什么无关。
- 候选行也带 `mutation-effect-ms` / `rebind-tax-ms`，audit evidence 里有同一对数。

这样 `null-ms` 远大于 `raw-ms` 的 run（JIT 预热、rebind 税）不会把「候选写得好」和「参照物被 rebind 拖慢」混成一个数；门仍然用同一轮的 null 作参考，报告同时把两段差写出来。

同一进程里的 null 是先量的，可能吃到 JIT 的第一次 tier-up；它超过 null job 自己测量的 1.5 倍时，门改用 null job 的数，候选行列 `ref-source=null-job`（否则 `same-process`；没有可用 null 时 `round`）。选择从不沉默。

### 11. 便宜筛选，再花 held-out

Checksum 失败的候选不做 held-out。正确的候选先在 `screen-n` 上计一次，**同时在同一 child 里量这次 screen 输入的 worldline 树**（目标自己的 `perf-worldline-measure`，没有就用 auto-probe）。screen 决策读候选的位点（组候选是各位点之和）对 null base 的同一组位点：只有位点明显更差（慢过两倍，并且慢过 base 加 slack）才 `screen-pruned`。base 树没有位点时退回整 kernel 的 `screen-ms`。活下来的才跑 held-out。候选行带 `screen-site-ms=… screen-base-site-ms=…`，报告写明 `screen-site=<site>`；位点快了但整 kernel 没动，screen 也能看见。

### 11b. 初始 profile 一个 batch child

spec 可以给 `profile-command`：一个命令，在自己的 child 里量完所有 region，按行打印

```
region bench-kernel ms 91 calls 1 stack bench-kernel
region k-ref ms 99 calls 4000 stack bench-kernel>k-ref
```

运行时只起这一个 child，`perf:parse-batch-regions` 把行变成和逐 region 路径相同的 rows，CCT / 热点 / 分享比都不变。报告写 `measure=batch-child`，notes 说明「one batch child timed every region」。没有这个键时仍是原来的每 region 一个 fresh child；单个 region 的 `ms` 语义不变。sum-scan 的 `profile-command` 指向 `perf-region.aura` 的 `AURA_PERF_REGION=all`。

### 12. 机器层库存和建议

`perf:sysinfo` 读 `/proc`、`/sys`，并在二进制存在时探测 `perf`、`lscpu`、`lsmem`、`numactl`、`dmidecode`、`bpftrace`。支持的 perf 事件和 `<not supported>` 分开记。`perf c2c` 只记录子命令在不在，不编造 hit。`perf:advice` 把程序热点和机器层分开：NUMA 节点数、单 socket、IPI 计数来自 `/proc/interrupts`，cache-line sharing 在 c2c 没采样时是 `skipped`。`aura-perf check` 默认采样 1 秒（`AURA_PERF_CHECK_SEC` 可加长），给出 CPU / 磁盘扇区 / 网卡字节 / IPI 的差分。

KEEP 时若 `AURA_SANDBOX=off`，读 compile 组的 `cascade_full_count` 和 `module_dirty_recompiles`。示例里 `world-rebuilt=0`。这是证据，不是另一道会把正确加速打回去的门。

### 12b. 每个 trial 的 engine 账

worker 在 trial 前后各读一次 `engine:metrics` 的 compile / mutate / jit / arena 组，差值写进结果和 evidence：`cascade-full`、`body-only`、`relower-full`、`dirty-recompiles`、`mutate-batches`、`mutate-dirty-ir`、`jit-compilations`、`jit-deopt`、`jit-fallback`、`arena-compacts`，以及 `world-rebuilt`（cascade 或 dirty recompile 大于 0）。

报告每个候选一行：

```
trial-engine linear-scan rebuild=0 cascade-full=0 body-only=2 relower-full=1 ...
```

候选行同时带 `rebuild=`。这回答的是「候选看起来快，但它是不是靠一次 full rebuild 换来的」：mutation 自身的收益和重编译/GC 的代价分开写，KEEP 时的 compile-delta 只是这条账的另一个读者。sandbox 不是 `off` 时快照返回 `available=0`，不把读不到写成 0。

### 12c. 工具就绪、权限和自动安装

机器上有没有 perf，和运行时能不能用 PMU，是两件事。`aura-perf doctor` 把这两层拆成一个值：

```
doctor tier=degraded os=ubuntu family=apt pretty="Ubuntu 26.10"
tool perf state=missing role=pmu
tool bpftrace state=missing role=bpf-probe wired=no
source pmu state=missing via="perf stat" wired=yes
source auto-probe state=ok via="workspace set! wrappers" wired=yes
source sched state=probe-only via="perf sched" wired=no
perm perf-events state=no-tool paranoid=2 why="no perf binary"
install group=pmu missing=perf optional=no command="sudo apt-get install -y linux-perf"
```

- **每个 source 都有 state 和 wired。** `pmu`、`region`、`auto-probe` 已经接进证据链；
  `perf sched`、`/proc/PID/schedstat`、`tracefs`、`bpftrace` 只做了探测，写 `wired=no`。
  所以「装了 bpftrace」不会假装运行时已经在读内核探针。
- **缺工具不是失败。** 没有 perf 时 tier 是 `degraded`，`region` 和 `auto-probe` 仍是 `ok`；
  树、调用次数和相对份额还在，只是没有 task-clock 的硬件计数。`doctor` 默认退出 0；
  `--strict` 才在 PMU 未就绪时退出 4。
- **安装是显式命令。** 每个缺的组打印 `install group=… missing=… command="…"`，按
  `/etc/os-release` 选 apt / dnf / pacman / apk / zypper / brew。默认只打印，不执行。
  `aura-perf doctor --install` 才执行，而且先跑 `sudo -n true` 预检：没有免密 sudo 就打印
  `install blocked reason=sudo-needs-tty` 并退出 4，绝不在这里等一个 TTY 输入。
  `AURA_PERF_DOCTOR_GROUPS=bpf` 可以只装可选组；默认跳过 `optional=yes` 的组。
  `sudo state=passwordless|needs-password|missing|not-needed` 先说明这次 `--install` 会不会
  卡在密码上；`needs-password` 就是调用方该去问用户的地方。
- **权限是给 agent 的 ask 行，不是弹窗。** 受限的 `perf_event_paranoid`、被禁的
  unprivileged BPF、没挂载的 tracefs 都变成
  `ask permission name=… command="…" why="…" fallback=…`。调用方（agent）把这一行
  转给用户或自己的审批层；运行时不会自己提权，也不会因为没有权限就写 0。
- **测试用真实的分支。** `tests/doctor_test.py` 用只含必要命令的 PATH 跑：
  缺 perf 的降级、可用的 perf、受限的 paranoid、被拒绝的 sudo、以及 dry-run 不碰包管理器。

度量：`doctor tier=full` 且 `source pmu state=ok` 时 PMU 进证据链；否则 `source auto-probe state=ok`
必须仍在，报告不能出现伪造的 task-clock。`AURA_PERF_DOCTOR_PARANOID` / `AURA_PERF_DOCTOR_BPF_DISABLED`
只覆盖探测值，方便在没有对应 /proc 文件的容器里验证同一个分支；它们不授予任何权限。

### 12d. 调度等待和尾延迟（性能之巅的第一层）

性能方法论里，平均值和中位数只能回答“典型情况”；候选看起来快了，也可能是
它恰好没被调度器罚站。运行时把这两类证据都做成值：

- **每个候选的 schedstat 差值。** worker 在每次 held-out 调用前后读
  `/proc/self/schedstat` 和 `/proc/self/status`；`wait-ms` 是 runqueue 等
  待，`cpu-ms` 是真正在 CPU 上的时间，`wait-pct` 是等待占比，另外还有
  timeslice 数、自愿/非自愿上下文切换。报告多一行：

  ```
  sched linear-scan samples=5 wait-ms=0 cpu-ms=41 wait-pct=0 slices=5 vol=2 invol=0 max-wait-ms=0
  ```

  这些数不需要 root、不需要 perf、不需要 tracepoint。读不到时写
  `available=0`，候选行不出现 `sched-wait-ms`，而不是写 0。
  `cpu-ms` 是线程级、毫秒取整，并含一次 schedstat 解析的约 1–2 ms；看
  `wait-ms` 和 `wait-pct`，不要把它当 perf 的 task-clock。
- **尾延迟分布。** 每次 `perf:time-checked` 同时返回 `p50/p90/p99/min/max/spread`
  （nearest-rank）。门仍然只比中位数；分布是证据，回答“快是不是靠一次幸运样本”。
  报告多一行：

  ```
  latency linear-scan p50-ms=9 p90-ms=9 p99-ms=9 max-ms=9 spread-ms=0
  ```

  候选行带 `heldout-p90-ms`。样本少于 2 个时不打印，避免把单个读数包装成分布。
- **这一层不改变 KEEP/ROLLBACK。** 它让“快”可解释：是 CPU 时间降了，还是
  等待时间变了，还是尾样本被调度噪声拉长。真正的门仍是 checksum、held-out
  中位数、位点地板和 protected。

方法论映射：`perf:sysinfo` / `check` 是机器层；CCT + calls + counters 是工作负载
刻画；`perf:mine` + 位点地板是 drill-down；schedstat 是 off-CPU/调度层的第一个
探针；尾延迟是延迟分析。USE 的 CPU/内存/调度层和 `perf sched` / ftrace /
bpftrace 的 adapter 仍在后面，未接的 source 在 `doctor` 里写 `wired=no`。

### 12e. USE：CPU、内存、调度

`性能之巅` 的 USE 把每个资源拆成 utilization / saturation / errors。`aura-perf use`
在 1 秒窗口上读 `/proc/stat`、`/proc/meminfo`、`/proc/vmstat`、`/proc/pressure/*`、
`/proc/loadavg`，输出三个资源行：

```
use cpu util-pct=16 sat=ok runnable=3 cpus=14 psi-avg10=-1 errors=unavailable
use memory util-pct=12 sat=ok available-kib=39404260 swap-used-kib=88432 psi-avg10=-1 errors=unavailable
use scheduler sat=ok runnable=3 blocked=0 load1=1.86 psi-avg10=-1
use io psi-avg10=-1 note="disk sectors and net bytes are in perf:check-sample"
```

- **utilization 和 saturation 分开。** CPU 忙不等于饱和：runnable 超过 CPU 数、
  PSI `some avg10` 高、或者 `procs_blocked` 大于 0 才是饱和。内存的 swap 占用本身
  不是饱和；`pswpin/pswpout`、直接回收扫描、`allocstall` 在窗口内有增量才算。
- **errors 不编造。** `/proc` 没有 CPU/内存错误计数，写 `errors=unavailable`，
  不写 0。磁盘和网络已经有 `perf:check-sample` 的扇区/字节增量，USE 这里不重复
  造 utilization。
- **窗口自己定。** `AURA_PERF_USE_SEC` 默认 1；0 表示只取瞬时快照。

这层是机器层，不是某个候选的账。候选自己的调度等待在 `sched` 行，尾延迟在
`latency` 行；两者和 USE 分开，避免把机器噪声记到候选头上。

### 12f. perf sched：唤醒延迟也是值

schedstat 说的是“这个任务等了多久”；`perf sched` 还能给出每个任务的 runtime、
切换次数、平均/最大唤醒延迟。`aura-perf sched` 把 `perf sched latency` 的文本
变成一行一个任务：

```
schedtask aura pid=123 runtime-ms=12.5 switches=4 avg-delay-ms=0.25 max-delay-ms=1.5
```

两种入口：

- `aura-perf sched --file out/sched-latency.txt`：只解析已有文本，不需要 perf、
  不需要权限。
- `aura-perf sched -- COMMAND [ARGS...]`：用 `perf sched record` 记录这条命令，
  再解析 `perf sched latency`。这一步要 perf 和 perf_event 权限；没有 perf 时打印
  `sched unavailable reason=no-perf`（退出 3），权限失败时打印
  `sched blocked reason=permission ... fallback=schedstat`（退出 4），不伪造轨迹。

`doctor` 的 `source sched` 仍写 `wired=no`：round 的自动路径用的是 schedstat，
`perf sched` 是给 agent 的诊断入口，不是每轮都开 trace。tracefs / bpftrace 的
`sched_switch` / off-CPU 采样还在后面，未接。

### 12g. sched_switch：on-CPU / off-CPU 是值

`perf sched` 给的是每个任务的唤醒延迟；tracefs 的 `sched_switch` 给的是
“谁在什么时候让出 CPU、谁被换上来”。`aura-perf trace` 把事件配对成每个任务的
on-CPU、off-CPU、切换次数和最长 off-CPU：

```
tracetrace tool=tracefs file=out/trace.txt events=3 window-ms=12
schedswitch task=worker pid=2 on-ms=5 off-ms=7 switches=2 max-off-ms=7 open=1
schedswitch task=aura pid=1 on-ms=7 off-ms=5 switches=3 max-off-ms=5 open=1
```

- **open=1 是明确的。** 任务在窗口结束时还在跑或还在等，`open=1`，不会被悄悄
  当成“已经结束”。窗口边界不是真实边界。
- **两种入口。** `aura-perf trace --file trace.txt` 只解析已有文本；
  `aura-perf trace --seconds N` 会清空 trace、打开 `sched_switch`、采样 N 秒、
  恢复原来的 `tracing_on` / `enable` 状态，再解析。后者需要已挂载的 tracefs 和写权限。
- **权限是显式的。** 没有 tracefs：`trace unavailable reason=tracefs-not-mounted
  command="sudo mount -t tracefs tracefs /sys/kernel/tracing"`，退出 3。有 tracefs
  但不可写：`trace blocked reason=permission command="sudo -v" fallback=perf-sched`，
  退出 4。不会在无权限时返回空轨迹假装成功。
- **不改变每轮 autotune。** round 仍用 schedstat；tracefs 是 agent 的诊断入口。
  bpftrace 的 off-CPU 聚合还没接，`doctor` 里仍是 `wired=no`。

`AURA_PERF_TRACEFS` 可以指向一个替代 tracefs 根（测试或容器里用）；
`AURA_PERF_TRACE_KEEP=1` 只用于保留已有 trace 文本做解析测试。

### 12h. bpftrace off-CPU：一行值，不交栈文本

tracefs 给的是全局切换轨迹；如果只关心一个 pid 的 off-CPU 总量，bpftrace 更直接：

```
offcpuctx tool=bpftrace file=out/offcpu.txt
offcpu pid=123 total-ms=12 max-ms=5 samples=3
```

- **只输出摘要。** bpftrace 程序在 `sched_switch` 上记录目标 pid 的让出时刻，下一次
  换入时累加 off-CPU；结尾打印 `total-ms`、`max-ms`、`samples`。不把调用栈或
  bpftrace 的原始 map 文本塞进 prompt。
- **两种入口。** `aura-perf offcpu --file offcpu.txt` 只解析已有输出；
  `aura-perf offcpu --pid PID [--seconds N]` 用 `timeout -s INT` 跑 bpftrace，
  再解析。后者需要 bpftrace 和 BPF 权限。
- **权限是显式的。** 没有 bpftrace：`offcpu unavailable reason=no-bpftrace
  command="aura-perf doctor --install" fallback=trace`，退出 3。权限失败：
  `offcpu blocked reason=permission command="sudo -v" fallback=trace`，退出 4。
- **不是每轮都开。** round 仍用 schedstat；bpftrace 是 agent 的诊断入口。
  `doctor` 的 `source bpf` 仍是 `wired=no`，因为自动轮次没用它。

`BPFTRACE_BIN` 可以指向替代二进制（测试里用假 bpftrace）。

### 12i. perf c2c：cache-line 争用也是值

`aura-perf c2c` 把 `perf c2c report --stdio` 的 `Trace Event Information` 块
收成一行：

```
c2c total-records=1234 loads=1000 stores=234 llc-hits=900 local-ram-hits=200 remote-hitm=34 remote-dram=10
```

- **两种入口。** `aura-perf c2c --file c2c.txt` 只解析已有报告；
  `aura-perf c2c -- COMMAND [ARGS...]` 用 `perf c2c record` 记录命令，再跑
  `perf c2c report --stdio`。
- **权限是显式的。** 没有 perf：`c2c unavailable reason=no-perf
  command="aura-perf doctor --install" fallback=profile`，退出 3。权限或 PMU
  不支持：`c2c blocked reason=permission command="sudo sysctl -w
  kernel.perf_event_paranoid=2" fallback=profile`，退出 4。
- **缺的计数不补 0。** 报告里没有的字段是 `-1`，不是“没有争用”。
- **不是每轮都开。** round 仍走 profile/CCT；c2c 是 agent 针对 cache 争用的诊断入口。
  `doctor` 的 `source pmu` 已说明 c2c 子命令是否在。

`perf mem` 仍只探测子命令；它需要另一套 `mem-loads` 采样和符号化，不在这层。

### 12j. perf mem：采样符号和占比

`aura-perf mem` 把 `perf mem report --stdio --sort symbol` 收成摘要加符号行：

```
memctx event=cpu/mem-loads,ldlat=30/P samples=12000 rows=2
memsym foo samples=1234 overhead-pct=12.34
memsym [.] bar samples=500 overhead-pct=5.0
```

- **两种入口。** `aura-perf mem --file mem.txt` 只解析已有报告；
  `aura-perf mem -- COMMAND [ARGS...]` 用 `perf mem record` 采集命令，
  再跑 `perf mem report --stdio --sort symbol`。
- **数字来自 perf。** 采样数、占比和符号是 perf 已经算好的；这里不编造延迟。
  没有 `# Samples` 行就是 `mem unavailable reason=no-sample`，退出 1。
- **权限是显式的。** 没有 perf：`mem unavailable reason=no-perf
  command="aura-perf doctor --install" fallback=profile`，退出 3。权限或 PMU
  不支持：`mem blocked reason=permission command="sudo sysctl -w
  kernel.perf_event_paranoid=2" fallback=profile`，退出 4。
- **不是每轮都开。** round 走 profile/CCT；mem 是 agent 针对 load/store 采样的诊断入口。

`perf mem` 的符号质量取决于目标二进制的符号和 perf 的符号化配置；没有符号时
perf 输出 `[unknown]`，运行时原样保留，不猜函数名。

### 12k. bcc cachestat：页缓存命中也是值

`aura-perf cachestat` 把 bcc `cachestat` 的表头加一行样本收成一个值：

```
cachestattool tool=bcc file=out/cachestat.txt
cachestat hits=1234 misses=5 dirties=0 hitratio-pct=99.6 buffers-mb=100 cached-mb=900
```

- **两种入口。** `aura-perf cachestat --file cachestat.txt` 只解析已有输出；
  `aura-perf cachestat --seconds N` 运行 bcc `cachestat 1 1`，带超时。
- **按表头取值。** `HITS` / `MISSES` / `DIRTIES` / `HITRATIO` / `BUFFERS_MB` /
  `CACHED_MB` 的列位置来自表头，不写死。
- **权限是显式的。** 没有 bcc：`cachestat unavailable reason=no-bcc
  command="aura-perf doctor --install" fallback=check`，退出 3。权限失败：
  `cachestat blocked reason=permission command="sudo -v" fallback=check`，退出 4。
- **不是每轮都开。** round 走 profile/CCT；cachestat 是页缓存行为的诊断入口。
  `doctor` 里 bcc 仍是 `probe-only`，没有假装每轮都在采。

`CACHESTAT_BIN` 可以指向替代二进制（测试里用假 cachestat）。

### 12l. bcc 直方图：runqlat / biolatency

`aura-perf runqlat` 和 `aura-perf biolatency` 把 bcc 的直方图收成桶值：

```
histctx unit=usecs buckets=3 total=8 max=7
hist unit=usecs bucket=2-3 count=5
hist unit=usecs bucket=4-7 count=3
```

- **用途不同。** `runqlat` 是调度器 run-queue 等待延迟；`biolatency` 是块设备
  I/O 延迟。两者都只输出桶和计数，不把 ASCII 分布条塞进 prompt。
- **两种入口。** `--file F` 解析已有输出；`--seconds N` 运行对应 bcc 工具
  （`runqlat 1 1` / `biolatency 1 1`），带超时。
- **单位来自表头。** `usecs` / `msecs` 原样写进 `histctx` 和每个 `hist` 行；
  `max` 是最后一个非空桶的上界，空桶不参与。
- **权限是显式的。** 没有 bcc：`tool unavailable reason=no-bcc
  command="aura-perf doctor --install" fallback=check`，退出 3。权限失败：
  `tool blocked reason=permission command="sudo -v" fallback=check`，退出 4。
- **不是每轮都开。** round 走 profile/CCT；这些是 agent 的定向诊断入口。

`RUNQLAT_BIN` / `BIOLATENCY_BIN` 可以指向替代二进制（测试里用假工具）。

### 12m. Arm SPE：load latency 也是值

`aura-perf spe` 把 Arm Statistical Profiling Extension 的采样收成摘要加符号行：

```
spe event=arm_spe_0// samples=750 rows=2 avg-weight=140 lost=2
spesym [.] hot_load samples=450 overhead-pct=60 weight=100
spesym [.] cold_store samples=300 overhead-pct=40 weight=200
```

- **两种入口。** `aura-perf spe --file spe.txt` 只解析已有报告；
  `aura-perf spe -- COMMAND [ARGS...]` 用 `perf record -e arm_spe_0//`
  采集命令，再跑
  `perf report --stdio --itrace=i1i -s symbol -F overhead,sample,weight1 -t '|'`。
- **`--itrace=i1i` 是去重条件。** 默认的 `perf report` 按 load / store /
  tlb-access 等分组，同一 SPE 记录可以出现在多组；直接相加会重复计数。
  `i1i` 只生成唯一的 instructions 组。`--file` 因此吃的是这条命令的输出。
- **weight 是 perf 的 weight，不是编造的纳秒。** `Weight1` 是 perf 对每个
  符号算的平均 weight；arm_spe 把 SPE latency 放在 weight 里，单位由
  实现定义。运行时原样输出，不换算。
  没有 weight 字段时是 `-1`，不是 0。
- **缺的计数不补。** 没有符号行、没有 `# Samples`、没有 weight，都保持
  `-1`；整个报告不可用时是 `spe unavailable reason=no-report`，退出 1。
- **没有 PMU 是显式的。** 没有 perf：`spe unavailable reason=no-perf
  command="aura-perf doctor --install" fallback=profile`，退出 3。
  perf 在但 `perf list` 和 `/sys/bus/event_source/devices/arm_spe_0`
  都没有 SPE：`spe unavailable reason=no-spe ... command="sudo modprobe
  arm_spe_pmu"`，退出 3；记录到一半权限失败：`spe blocked
  reason=permission ...`，退出 4。SPE 是硬件能力，装包不会产生 PMU；
  VM 还需要 hypervisor 透传。
- **不是每轮都开。** round 走 profile/CCT；SPE 只在 `diagnose` 的规则
  全部不匹配时跑一次。`doctor` 的 `source spe` 说 PMU 在不在、是否 wired；
  `sysinfo` 的 `spe` / `spe-why` / `spe-fix` 给出同一事实。

`AURA_PERF_SPE_EVENT` 可以覆盖事件名（默认从 `perf list` 取
`arm_spe_0//`；末尾单个 `/` 会补成 `//`），`AURA_PERF_SPE_PERIOD` 是
`-c` 采样间隔（默认 1000）。

**`diagnose` 的第二意见。** profile 的规则全部不匹配（`class=unknown`）、
目标是 native、且机器有 SPE 时，`diagnose` 再跑一次 `spe`，把符号级的
weight 交给 `perf:classify` 的第三个参数。规则很窄：热点用户帧必须同时是
长延迟 SPE 行（weight ≥ 全体平均的 1.25 倍）并占至少 5% 的 SPE 样本；
命中后 class 是 `memory-latency-bound`，edit site 仍是 profile 的热点帧，
`evidence.spe` 带 weight、平均值、样本占比和 artifacts。已经匹配的类不会被
SPE 覆盖；没有 PMU 时只是 `evidence.spe.available=false, reason=no-spe`，
分类保持 `unknown`。`spe` 也支持 `--pid PID [--seconds N]`，所以
`diagnose --pid` 走同一条路。

### 13. 模型提议者只提议

`perf:llm-propose` 经 `std/llm` 的 `llm:chat` 问一次模型（aura-perf#29）。接线（三个环境变量）和调用预算写在 README 的「模型提议者」里。这里是边界：

- **证据是文本。** 报告自己打印的 `hotspot` / `counter` 行、门要比的数、可 rebind 的 define 的源码、catalog 和这个热点上的负例。不送图，不塞 data URL，也不交 perf script 原文。
- **回答只变成候选 hash。** `id`、`target`、`genome`、`thought`、`proposer`。回答里的判定字段不复制，所以到不了门。
- **和规则候选走同一条路。** 封了印的 protected 边界、负例记忆、trial 子进程、checksum、held-out、地板、总线上的约束。模型没有 KEEP 权。
- **是加法。** 模型候选出自己的 allowance（spec 的 `llm` hash `budget`，缺省 2），不动 intend 的预算；一条模型候选的失败不算规则路径的 trial 基础设施故障，第二轮照常。
- **在 fiber 上，和 headroom 并行。** `perf:parallel-propose-headroom` 用 `orch:parallel` 同时跑模型调用和 headroom probes；两者都只读 profile / gate reference，join 后才进第一轮。`orch:parallel` 不可用时同一对 thunk 顺序执行，round 不被调度器卡住。
- **进 trial 之前的检查。** target 是这一轮可 rebind 的 define；`genome` 恰好是一个同名同参数的 `(define …)`，没有第二个顶层 form；不点名有副作用的原语（`shell`、`write-file`、`set!`、`eval`……），带命名空间的名字只能是证据里出现过的 define；和 catalog 里某条只差排版的是重复。这是卫生检查，不是边界：边界仍然是 checksum 和 held-out。
- **密钥不落盘。** 传输层的错误文本和模型的句子进报告之前，密钥被换成 `[redacted]`。

度量：报告的 `llm-proposer`、`llm-candidate`、`llm-rejected`、`llm-budget-used` 行。测试：`tests/llm_propose_test.aura`（提议者本身，chat 是传入的过程，不碰网络）、`tests/llm_round_test.aura`（候选怎么进一轮）、`tests/llm_proposer_test.py`（真实的一轮，对面是本机的假 provider）。

### 14. 非 Aura 目标的原生 profile

`aura-perf profile --pid PID --seconds N`（或 `-- COMMAND`）对任意进程跑
`perf record`，输出当前目录的 `out/profile.txt`、`out/profile.json` 和
`out/perf.data`。它不需要 Aura 二进制、workspace 或 LLM；Redis、Postgres、
游戏服务器和批处理二进制都能用。PMU 不支持的计数器写成 `<not supported>`，
不写成 0。

边界：`profile` 只给证据。`autotune` 要能 `mutate:rebind` 目标 define，
所以只对 Aura 目标做自动 trial / KEEP / ROLLBACK；Redis 的 C 代码不会在这里
被改写。先用 native profile 找到瓶颈，再在目标自己的语言里改。

## 部分

### 观察、试探、证明、提交是同一语言

Trial 在子进程的 `evo:trial` 里做，live 指纹不变；过门才在父进程 snapshot → rebind → 再测，失败则 restore。KEEP 只认 gate。`(perf:intend-seal …)` 把 checksum、最低加速和 protected 收成一次运行里改不掉的值。

类型门在 trial 之前：`(mutate :check target genome)` 在父进程里读 workspace、在 call-local 存储里 parse + typecheck、什么都不写。不过的候选是 `candidate <id> ROLLBACK reason=type-gate`，没有 job 文件、没有子进程、没有 screen、没有 held-out；诊断单独一行 `type-gate <id> <tag>: <message>`，audit 里也有。它不占 intend 的预算，但当轮就进 `refused`，下一轮不会再排。构建上没有 `mutate:check` 时返回 `unavailable`，候选照旧进 trial，不把「门不可用」当成「候选错了」。

### 计数器 join 到节点

有 perf 时，task-clock、cpu-clock、page-faults、context-switches 在 profile 的 `counters` 里。硬件事件不支持就列入 `events-unsupported`，不写成 0。没有 perf 二进制时，CCT 节点上的毫秒来自 region timer，报告里写明硬件计数器没有读。page-faults 在各 define 上几乎一样，不拿来选热点。

### 机器层探针还没采样

`perf c2c`、`perf mem`、`perf sched` 只回答子命令是否存在；`doctor` 把它们标成 `wired=no`。cache-to-cache、跨 die 的命中数没有测到就是 `skipped`，没有 0。SPE 见 12m：PMU 不在时 `source spe` 和 `sysinfo` 都写 `missing` / `not-found`。bpftrace 未安装就不运行，安装了也还没有 adapter。

## 未开始

- **语义火焰**：代价归到 intent、策略阶段、规则，而不只是 define 名。
- **Kernel / C 下沉**：`aura-kernel-sink` 作为 autotune 的一种假设。没有 GPU 就不报 SOL。
- **Warpline 等 trace**：另一种 CCT 采样源，填同一套 `perf:cct-*` 查询。
- **跨运行的机器层负例**：同一次 autotune 里的负例已经按热点记住；机器建议还没有自己的跨次记忆。

### 11. 一句话定位与闭环（`diagnose` / `fix` / `verify` / `diff` / `query` / `eval`）

`aura-perf diagnose`（#47）把「为什么慢」变成一条命令：采样 → 符号化（#48）→ 分类（#49）→ 假设（#50）→ 一个 JSON。输出里 `bottleneck` 是根因（符号、文件、行、占比、类别、证据），`hypotheses[]` 每条带 `edit_site`（`file:line` 或函数）、`change`、`constraint`（可执行的行为约束）、`metric`（目标指标）、`verify`（可直接复制的验证命令）、`risk`。没有证据就不给行号：`unknowns[]` 会写 `no-debuginfo`、`libc-unresolved`、`python-frames-only`，并说明下一步该采什么。

分类表在 `lib/perf/classify.aura`，专家可以加规则：`linear-scan`、`repeated-rescan`、`alloc-heavy`、`lock-contention`、`syscall/io-bound`、`cache-miss-bound`、`memory-latency-bound`（SPE 第二意见）、`gc/runtime`、`unknown`。每条规则带证据与置信度；不匹配就是 `unknown`，不猜。

`aura-perf fix --target FILE.aura --cmd 'aura FILE.aura'`（#52、#54）不需要手写 spec，也不需要 worker：运行时把目标源码变成可测的 seed（`display` 的值成为 oracle，目标自己的 define 仍然可 rebind），kernel 取真正产生输出的那个 display/print form，参数名避开目标源码里的全局绑定；生成的 `out/spec.generated.aura` 带非空默认输入（`perf:range n`），并开启 baseline 可测性检查：baseline 采样是 0 ms 时直接报 `target-unmeasurable`（`fix` 退出 3 并提示写 spec），不再跑完候选再报 `intend-met=0`。普通 spec 可以改完重跑 `aura-perf autotune out/spec.generated.aura`，然后跑完整的 KEEP/ROLLBACK 闭环。规则提议者给每个 define 一条 memoize 候选（门判对错），模型提议者（`LLM_*`）可以再加。

`aura-perf verify --patch p.diff --build '…' --cmd ./slow`（#55）给非 Aura 目标一条闭环：补丁在**副本**里应用、编译、运行，输出一致且更快才是 KEEP；原目录一个字节都不动。

`aura-perf diff A.json B.json` 与 `aura-perf query FILE.json --hot N|--subtree NODE|--callers SYM|--class C`（#53）把 CCT 的查询从 Aura 库搬到 CLI：两次 profile 的差异（节点增减、耗时变化、热点排名、类别变化）与常用查询，JSON 同一套 envelope。

`aura-perf eval`（#57）跑 `tests/scenarios/` 的一句话场景集，报告成功率与 P50/P90。场景集覆盖：C 的线性扫描（S1）、Aura 解析器的平方重扫（S2）、Python 线性扫描（S3）、干净 HOME 的安装（S4）、Aura 目标的闭环（S5）、受限权限环境（S6：stub perf 拒绝调用链与 cycles 事件，降级链必须找到还能用的档位并说明 `degraded=true`）。

`aura-perf` 的机器可读输出统一成一个 envelope（#46）：`schema_version`、`kind`、`ok`、`exit_reason`、`aura`、`environment`、`artifacts`，schema 见 [schema.md](schema.md)。退出码：0 成功、1 目标失败但有数据、2 用法错误、3 工具/权限不可用（带 `fix`）、4 未达标。

### 12. 受限环境里的降级链（#42、#43、#60）

`scripts/perf-probe.sh` 是唯一的探测点，`profile` 与 `doctor` 共用：调用链 `dwarf → fp → g → none`，事件 `cycles → cpu-clock`，逐级试到能用为止。选中的档位写在 `environment.profile_mode`、`event`、`callgraph` 里，`degraded=true` 表示不是最强档。全部不可用时按错误分类（`no-perf` / `paranoid` / `no-pmu` / `no-samples`），退出码 3，JSON 带 `fix` 命令。

事件以**数据里真的那个**为准（#60）：没有 PMU 的机器上 `perf record -e cycles` 不会失败，perf 打一行 `trying to fall back to task-clock`，退出码 0，照样用软件事件写出数据。probe 用 `perf evlist -i` 把事件读回来（老 perf 没有 `evlist` 时读 record 日志里的 fallback 行），`environment.event` 写实际事件，`requested_event` 写请求的事件，并给出 `degraded=true`、`degrade_reason=event-fallback`。`profile` 写出 `perf.data` 后再核对一次：报告与 `profile.json` 里是实际事件，不是请求的事件。

`doctor` 不再只读 sysctl：它跑的是 `profile` 真正会跑的那次采样，所以 `doctor` 的 `profile-mode` 就是 `profile` 的行为。`doctor --install` 打印的是**安装之后**的状态。

## 实施顺序

1. 已做：目标程序的测量 → CCT → `perf:mine` → 策略基因 → protected 拒绝 → 并行 trial（每条 worldline 一棵 CCT）→ KEEP → 负例按位点 + profile 指纹 → intend 门。
2. 已做：`aura-perf sysinfo` 和 `aura-perf check` 把机器库存收成 Aura 值。缺工具就写 skipped。
3. 下一步：语义火焰，然后才是 kernel 下沉、c2c 采样和外部 trace。
4. 已做：模型提议者经 `std/llm` 接上，候选是 catalog 条目，走同一道门，没有 KEEP 权（13）。

不要做的：HTML/SVG 火焰图、perf script 原文进模型、给人看的仪表盘或审批页。
