# 脚本说明

这里放本地开发和测试脚本。

## 文件

- `start-dev.ps1`：后台启动后端和前端，健康检查与 API 代理检查通过后才报告成功。
- `start-backend.ps1`：单独后台启动并登记后端。
- `start-frontend.ps1`：单独后台启动并登记前端；支持 `-Preview` 启动构建预览。
- `stop-dev.ps1`：只停止已登记且 PID、启动时间、可执行文件和项目路径匹配的进程；不按端口杀进程。
- `dev-common.ps1`：共享配置、解释器选择、启动锁、进程记录与就绪检查。
- `check-env.py`：只读检查后端依赖和配置；不写库、不调用模型、不输出密钥。
- `test_dev_lifecycle.py`：使用临时库、临时日志与临时端口验证 Windows 启停流程，需已安装前端依赖并完成构建。
- `test-backend.ps1`：运行隔离的后端离线测试，支持 `-Python` 指定解释器，并透传测试退出码。
- `check.ps1`：依次运行后端测试、前端回归测试、类型检查和生产构建；任何阶段失败即返回非零退出码。
- `check-clean-checkout.py`：从指定提交建立独立检出，创建全新 Python 虚拟环境与 npm 缓存，按锁安装依赖并复现 Windows CI 检查；不推送或触发远端工作流。
- `data_tools.py`：创建一致性备份、校验、恢复到新路径、生成旧会话与小说索引；只依赖 Python 标准库。
- `evaluate_workspace_review.py`：显式调用真实模型评估固定审稿样例，需 `--run`；输出到新的 `runtime/` 子目录，不写作品、不切换服务配置。支持 `--providers dashscope deepseek ark`、`--split development|holdout` 和 `--protocol current-v2|grounded-v3`，最多同时请求两个模型，每个请求限时 120 秒，不自动补正；渠道请求失败后停止该渠道剩余样例。
- `workspace_review_grounding.py`：仅供上述评测的上游依据协议原型，尚未接入产品；不能把它的可用性当作当前页面能力。

## 常用命令

首次配置（已有 `config.local.ps1` 时不要覆盖）：

```powershell
Copy-Item config.example.ps1 config.local.ps1
```

编辑本地文件中的端口、可选解释器、模型变量。启动和测试脚本会加载它，其赋值覆盖继承的
环境变量；`-NoLocalConfig` 可跳过加载。配置文件是本地 PowerShell 脚本，不读取不可信来源。
真实密钥不提交 Git，禁止使用 `VITE_*` 存放密钥。无需配置模型也可以启动本地兜底模式。

Python 选择顺序为：`-Python` 参数 → `CAMPUS_PYTHON` → 项目 `.venv\Scripts\python.exe`
→ PATH 中第一个 `python`，不再依赖固定 Miniconda 路径。后端启动和后端测试使用同一套规则。
独立前端启动（包括 `-Preview`）只检查 Node/Vite，不解析 Python；无效的 `CAMPUS_PYTHON`
不会阻止前端启动。前端的 API 请求仍需要对应后端服务可用。

默认端口为后端 8766、开发前端 5176、预览前端 4176，均仅监听 127.0.0.1。
对应配置为 `CAMPUS_BACKEND_PORT`、`CAMPUS_FRONTEND_PORT`、`CAMPUS_PREVIEW_PORT`。
端口占用时启动失败，不自动换端口、不停止原有进程。`CAMPUS_DB_PATH` 可选择独立数据库，
相对路径从项目根目录解析；默认仍为 `data/campus_lite.db`。

直接运行 Python 或 npm 不自动加载 PowerShell 配置。如需使用本地配置，先在同一终端执行
`. .\config.local.ps1`。直接运行 `python backend/run.py` / `npm run dev` 的进程没有登记，
请在原终端用 Ctrl+C 停止；停止脚本不会接管这些进程。

数据备份：

```powershell
python scripts/data_tools.py backup
```

默认备份保存在 `data/backups/`，不会写入正式数据库。`verify` 与 `inventory` 只读；
`restore` 只创建新路径中的副本，拒绝覆盖文件。完整命令和旧数据找回说明见
[data/README.md](../data/README.md)。备份、恢复副本和私人索引不纳入 Git。
如果修改了数据库位置，先加载本地配置，或给备份和索引命令显式传入 `--database`。

运行项目统一检查：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
```

指定 Python：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1 -Python "D:\APP\miniconda3\python.exe"
```

统一检查不启动或停止服务，不调用真实模型接口。后端测试只在临时目录创建数据库，
结束后清理；前端构建会更新被 Git 忽略的 `frontend/dist/`。请先安装项目依赖。

验证提交能否从零安装并通过检查（Windows、Python 3.12、Node 24、npm 11）：

```powershell
python -B scripts/check-clean-checkout.py --revision HEAD
```

只检出已提交内容，不复制 `config.local.ps1`、数据、原有虚拟环境或 `node_modules`。
使用公共 PyPI/npm 源，pip 禁用缓存与隐式依赖解析，由锁文件安装全部列出的包并用
`pip check` 核对依赖完整性；npm 使用新缓存和 `npm ci`。随后执行统一检查、临时服务
生命周期检查，并核对检出目录没有版本控制文件变化或意外未跟踪文件。
过程会访问包源，但不调用模型。每次运行保留 `runtime/clean-checks/` 下的独立检出、
安装环境、日志与 `report.json`，失败也保留便于排查；该目录被 Git 忽略。
本机复现不等于远端 GitHub Actions 已成功运行，报告须分别说明两者。

启动本地开发环境：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-dev.ps1
```

停止本地开发环境：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stop-dev.ps1
```

仅停止前端或预演停止：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stop-dev.ps1 -Services frontend
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stop-dev.ps1 -WhatIf
```

进程记录在 `runtime/dev-processes.json`，新日志按每次启动分组，保存到
`runtime/logs/<时间-标识>/` 下的 `backend.out.log`、`backend.err.log`、
`frontend.out.log`、`frontend.err.log`。Vite 缓存也移到 `runtime/vite-cache/`。
这些内容不提交 Git；根目录已有旧日志保留。运行期间不要删除进程记录。
启动失败会停止本次已经启动的服务；无法确认身份的进程会保留记录并报告，不强行终止。

运行后端全量测试：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test-backend.ps1
```

运行前端构建：

```powershell
cd frontend
npm run build
```

构建后启动完整本地预览（后端 + 前端 4176）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-dev.ps1 -Preview
```

预览也代理 `/api` 到配置的后端。单独打开 `dist/index.html` 不提供 API 代理，不是完整运行方式。
已经登记运行的同类服务需先停止，再切换模式。

可单独运行启停集成验证：

```powershell
python -B scripts/test_dev_lifecycle.py
```

它会实际启动本地进程并在结束后停止，只访问临时数据库；不调用真实模型。
`CAMPUS_RUNTIME_DIR` 用于将该演练的进程记录、缓存与日志隔离到临时目录。

本轮验证环境：Windows PowerShell 5.1、Python 3.12.3、Node 24.14.0、Vite 6.4.2；
后端已安装 FastAPI 0.136.1、Uvicorn 0.46.0、Pydantic 2.10.6、HTTPX 0.28.1。
这是本机验证记录，不是新的依赖版本限制；本轮没有升级依赖。

## 事实与章节交接诊断

运行真实模型诊断：

```powershell
python -B scripts/evaluate_workspace_facts.py --run --provider dashscope --output runtime/fact-diagnostic-new
```

此命令从项目根目录执行，读取当前进程环境中的模型配置并产生付费请求。每次固定 11 次请求：4 份正文分别用原版和候选协议提取，1 次批量核对 8 条引用支持关系，2 次检查章节停止位置。可将 provider 改为 `deepseek` 或 `ark` 做同样对照；不自动切换提供方、重试或修复输出。

加上 `--split holdout` 则使用新冻结的四篇故事片段，只进行 8 次成对提取，不重复开发集的引用判断和交接检查。每篇有 6 项预先列出的关键检查点，判定规则和检查点保存在测试样例中，但模型只收到正文。原版和候选提示词保持不变；留出结果一旦用于修改提示词，就只能作为后续开发证据，不能再声称是未见测试。

全部样例和请求在首个请求前冻结；结果只写入 `runtime/` 下不存在的新目录。脚本不读取或修改应用数据库，不启动、停止服务，也不改模型配置。`workspace_fact_evaluation.py` 仅供实验使用，多个引用原样保留为独立片段，没有接入正式事实协议。结构解析成功不代表语义正确；提取结果必须人工核对完整性、事实拆分和证据覆盖。请求失败会提前停止并记录，查看 `summary.json` 中的状态，不以进程正常退出判定模型通过。

## 事实补正失败案例回放

```powershell
python -B scripts/evaluate_workspace_fact_repair.py --run --provider dashscope --output runtime/fact-repair-new
```

这是已审阅的 M4h 开发回归，不是未见留出测试。使用固定的虚构正文做两项检查：重新提取（失败后最多补正一次），以及对历史超限引用输出做定向补正（不再追加补正）。最多三次付费请求，无网络重试；提供方也可选 `deepseek` 或 `ark`。所有调用均显式传 `response_format={"type":"json_object"}`，与当前生产提取/检查一致；这不是 JSON Schema 模式，仍做字段、引用及补正保护验证。提供方拒绝参数时不静默退回普通文本。请求失败提前停止，结构失败保留原始输出，不以脚本退出码判断模型通过。

脚本在调用前冻结正文、初始请求和代码指纹，响应触发的补正请求在发送前保存；只写入新建的 `runtime/` 目录，不访问应用数据库、不启停服务、不改变模型配置。`summary.json` 只报告结构与补正保护结果，证据是否完整支持表述仍需人工核对。补正合并后事实仍是候选。

## 章节交接与作者要求回归

```powershell
python -B scripts/evaluate_workspace_handoff.py --run --provider dashscope --output runtime/handoff-new
```

使用已审阅的虚构故事，检查模糊停止位置、明确未办理与条件式未来表述、作者要求的传递、真实修订及事实提取。最多十次付费请求，每个结构化任务最多补正一次，无网络重试；`review`、`extract_facts` 使用 JSON Object，修订使用文本。可选 `deepseek` 或 `ark`，不改变应用默认模型。

在首个调用前冻结样例、初始请求和代码指纹；新修订正文对应的检查输入及补正请求在发送前保存。仅写新建的 `runtime/` 目录，不访问作品数据库或启停服务。`summary.json` 的 `valid` 仅代表结构合法；新修订检查中的期望 `passed` 表示希望修订成功，不是预先认定生成正文正确。必须人工审阅实际正文、理由与引用，不能只统计判定标签。这是开发回归，不是留出测试或页面全流程验收。

M4m 明确边界的模型比较可增加 `--fixture backend/tests/fixtures/workspace_handoff_comparison.json`，分别指定提供方并使用不同输出目录。该样例已冻结判定标准，并明确允许未来规则说明、禁止开始拿表/读表/填表。每个提供方最多十次调用；六份初始请求相同，生成修订后的复查输入因正文不同而不同，不能把自查判通过比例当成共享输入的比较。该组也是开发案例，不用于推断总体准确率。

## 修改原则

- 脚本应保持 Windows PowerShell 友好。
- 默认端口和 README 总览保持一致：后端 `8766`，前端 `5176`。
- 新增脚本时说明用途、是否会写文件、是否会停止进程。
