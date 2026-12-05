# 星地切换 · 研究报告

[阅读 PDF](paired-handover/report.pdf)　·　[编辑 Word](paired-handover/report.docx)　·　[查看 Markdown](paired-handover/report.md)　·　[图源](paired-handover/figures/)　·　[逐页校样](paired-handover/previews/)

[答辩幻灯片（PDF）](paired-briefing/paph-defense.pdf)　·　[可编辑 PowerPoint](paired-briefing/paph-defense.pptx)　·　[逐页讲稿](paired-briefing/talk.md)

**报告回答什么？** 多个终端争用卫星和网关容量时，联合规划能否改善低服务终端的满足率？图 2 展开十个配对种子，表 3 给出五项预注册条件的联合判定。第 6 节把规划消融与执行机制分开，第 7.1 节区分完整实测、笔记本子集与条件估算。

**规划时限（条件估算）：通过**<sup>*</sup>

\* 换算后：假定同一完整负载下每次规划均提速 2.30 倍，云端实测 p95 11.30 s ÷ 2.30 = 4.91 s（门槛 < 5 s）。

## 读者可以核对什么

- [逐项来源](paired-handover/sources/manifest.json)登记原始位置、公开副本和 SHA-256。[主实验逐案行](paired-handover/sources/paper/policy_metrics.csv)与[消融逐案行](paired-handover/sources/ablation/policy_metrics.csv)可核对图 2 的两臂和图 3 的每一格；已发布的配对统计给出差值、95% 区间和样本数。
- [证据索引](paired-handover/defense-evidence.json)列出冻结基线、四个研究分组及计时口径。[九张桌面和手机实屏](paired-handover/sources/ui/manifest.json)使用同一已保存的运行与基准，可直接查看[桌面悬停 ⓘ 时的首页](paired-handover/sources/ui/overview_tooltip.png)。[渲染记录](paired-handover/render.json)记录页数、工具版本与校样分辨率。
- [报告的参考与取舍](../references/report-edition.md)列出文稿与图表的设计来源，以及领域文献各自研究的问题。四张科学图均附可编辑的 SVG、矢量 PDF 和供 Word 嵌入的 PNG。回放图保留原始截屏分辨率。

下载或克隆后，在 `reports/paired-handover/` 执行 `sha256sum -c SHA256SUMS`，可逐文件校验正文、可编辑图源、全部校样和随附来源的字节。

## 启动配套工作台

这里的 `paph` 包与前端用于多终端共享容量模型。单终端模型仍使用原仓库的实验入口及 `results/`。运行工作台需要 Python 3.11–3.13、uv，以及仓库 `.node-version` 指定的 Node。先执行 `uv sync --frozen --extra api --extra tle --extra materials` 和 `IBM_TELEMETRY_DISABLED=true npm ci` 安装依赖，再从仓库根目录分别启动：

```sh
uv run paph serve --host 127.0.0.1 --port 8000 --store-root artifacts \
  --calibration src/paph/resources/fixtures/calibration
# 另开终端：
npm run dev --workspace frontend -- --host 127.0.0.1
```

打开 <http://127.0.0.1:5173/>。首次使用可在 **双终端夹具** 场景创建任务，或直接查看上面的已发布实屏。

## 重制与校验

使用冻结研究目录、已核对的文献和固定渲染工具，可运行 `paph materials --report-only` 向**新目录**重制报告。读本附带的 CSV 可用于复核图表；逐案从轨迹重算指标需要原离线包。详细输入、依赖与许可见[来源清单](../references/manifest.json)和[版权说明](../references/RIGHTS.txt)。
