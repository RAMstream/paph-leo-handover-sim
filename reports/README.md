# 星地切换 · 研究报告

[阅读 PDF](paired-handover/report.pdf)　·　[编辑 Word](paired-handover/report.docx)　·　[查看 Markdown](paired-handover/report.md)　·　[图源](paired-handover/figures/)　·　[逐页校样](paired-handover/previews/)

**报告回答什么？** 多个终端争用卫星和网关容量时，联合规划能否改善低服务终端的满足率？图 2 展开十个配对种子，表 3 给出五项预注册条件的联合判定。第 6 节把规划消融与执行机制分开，第 7.1 节区分完整实测、笔记本子集与条件估算。

## 读者可以核对什么

- [逐项来源](paired-handover/sources/manifest.json)登记原始位置、公开副本和 SHA-256。[主实验逐案行](paired-handover/sources/paper/policy_metrics.csv)与[消融逐案行](paired-handover/sources/ablation/policy_metrics.csv)可核对图 2 的两臂和图 3 的每一格；已发布的配对统计给出差值、95% 区间和样本数。
- [证据索引](paired-handover/defense-evidence.json)列出冻结基线、四个研究分组及计时口径。[八张桌面和手机实屏](paired-handover/sources/ui/manifest.json)绑定同一已保存的运行与基准。[渲染记录](paired-handover/render.json)记录页数、工具版本与校样分辨率。
- [报告的参考与取舍](../references/report-edition.md)将论文、开源实现、作者规范和本项目数据分开。四张科学图分别有可编辑的 SVG、矢量 PDF 和供 Word 嵌入的 PNG。回放图保留真实截屏分辨率。

下载或克隆后，在 `reports/paired-handover/` 执行 `sha256sum -c SHA256SUMS`。这会检查正文、可编辑图源、全部逐页校样和随附来源的字节，不会重跑实验。

## 启动配套工作台

保留原仓库的单终端实验入口；这里的 `paph` 包与前端用于独立的多终端模型，不能与旧 `results/` 直接拼表。需要 Python 3.11–3.13、uv，以及仓库 `.node-version` 指定的 Node。安装 `uv sync --frozen --extra api --extra tle --extra materials` 和 `IBM_TELEMETRY_DISABLED=true npm ci`。从仓库根目录分别启动：

```sh
uv run paph serve --host 127.0.0.1 --port 8000 --store-root artifacts \
  --calibration src/paph/resources/fixtures/calibration
# 另开终端：
npm run dev --workspace frontend -- --host 127.0.0.1
```

打开 <http://127.0.0.1:5173/>。首次使用可在 **双终端夹具** 场景创建任务，或直接查看上面的已发布实屏。

## 重制与校验

具备原冻结研究目录、所核文献及固定渲染工具时，使用 `paph materials --report-only` 向**新目录**重制报告。公开读本支持按 CSV 复核图表；从头重算每个案例需原离线包的完整轨迹。详细输入、依赖与许可见[来源清单](../references/manifest.json)和[版权说明](../references/RIGHTS.txt)。
