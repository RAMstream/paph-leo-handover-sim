import {ciPlotData, estimate, interval, num} from './evidence.mjs';

export const theme = {
  name: 'Sage Calm · 星地切换', headFontFace: 'Noto Serif CJK SC', bodyFontFace: 'Noto Sans CJK SC',
  colors: {dk1: '23332E', lt1: 'FFFFFF', dk2: '425650', lt2: 'EAF2EF', accent1: '84B59F', accent2: '50808E',
    accent3: '36645A', accent4: '8B4C39', accent5: '6A6788', accent6: 'CEDBD6', hlink: '276578', folHlink: '65577B'},
};
const sections = {1: '研究问题', 3: '文献与方法', 7: '实验与判断', 11: '问答附录'};
const refShort = ['PreHO', '联合切换与码率', '容量感知 DDQN', 'MCS-B&P'];
const sourceLabel = ['协调与预测执行', '多用户切换与视频码率', '容量约束与可选动作', '路径主问题与动态规划定价'];
const scopeLabel = ['预先规划仍需处理执行偏差', '本文不优化视频质量', '本文不训练策略网络', '仅求解保留的有限路径列'];

// Reserve the lower margin for source IDs, not decorative strips. Each layout provides
// a real title placeholder; substantive visuals below it are normal editable objects.
export function render(pres, view, pages, screenshot) {
  const C = pres.SchemeColor, T = pres.ShapeType, e = view.e;
  const charts = [];
  pres.layout = 'LAYOUT_WIDE';
  pres.theme = {headFontFace: theme.headFontFace, bodyFontFace: theme.bodyFontFace};
  pres.author = 'PAPH 研究工作台'; pres.subject = '共享容量约束下的多终端协同选星';
  pres.title = '多终端容量竞争下的星地切换';
  for (const [layout, type] of [['Opening', '研究问题'], ['Evidence', ''], ['Appendix', '问答附录']]) {
    const options = {name: 'assertion', type: 'title', x: 0.66, y: type ? 1.02 : 0.55, w: 12.02, h: 0.82,
      margin: 0, fontFace: '+mj-lt', fontSize: 36, color: C.text1, bold: true, valign: 'middle', lang: 'zh-CN'};
    const objects = [{placeholder: {options}}];
    if (type) objects.push({text: {text: type, options: {x: 0.68, y: 0.55, w: 3.6, h: 0.30, fontFace: '+mn-lt',
      color: C.accent3, fontSize: 15, margin: 0, isTextBox: true, objectName: '章节', bold: true}}});
    pres.defineSlideMaster({title: layout, background: {color: C.background1}, margin: 0.5, objects,
      slideNumber: {x: 12.10, y: 6.59, w: 0.53, h: 0.28, fontFace: '+mn-lt', fontSize: 13, margin: 0, align: 'right', color: C.text2}});
  }
  let section;
  for (const p of pages) {
    if (sections[p.id]) { section = sections[p.id]; pres.addSection({title: section}); }
    const slide = pres.addSlide({masterName: p.id === 1 ? 'Opening' : p.id > 10 ? 'Appendix' : 'Evidence', sectionTitle: section});
    slide.addText(p.title, {placeholder: 'assertion'});
    const text = (content, x, y, w, h, opts = {}) => slide.addText(content, {x, y, w, h, lang: 'zh-CN', fontSize: 21,
      color: C.text1, margin: 0, valign: 'middle', fontFace: '+mn-lt', isTextBox: true, objectName: typeof content === 'string' ? content.slice(0, 50) : '图中标签', ...opts});
    const label = (s, x, y, w, h, opts = {}) => text(s, x, y, w, h, {fontSize: 15, color: C.text2, ...opts});
    const head = (s, x, y, w, h = 0.48) => text(s, x, y, w, h, {fontSize: 23, bold: true, color: C.accent3});
    const foot = s => label(s, 0.68, 6.52, 11.28, 0.4, {fontSize: 13});
    const shape = (kind, name, x, y, w, h, fill, border = fill) => slide.addShape(kind, {objectName: name, x, y, w, h,
      line: {color: border, width: 1.3}, fill: {color: fill}});
    const node = (s, x, y, w, h, fill = C.background2, border = C.accent2) => {
      shape(T.rect, `示意节点｜${s}`, x, y, w, h, fill, border);
      text(s, x + 0.10, y + 0.03, w - 0.20, h - 0.06, {align: 'center', bold: true, fontSize: 21});
    };
    const edge = (x1, y1, x2, y2, {color = C.accent2, dashType = 'solid', width = 2.4, arrow = true} = {}) =>
      slide.addShape(T.line, {objectName: '关系或时间方向', x: Math.min(x1, x2), y: Math.min(y1, y2),
        w: Math.abs(x2 - x1), h: Math.abs(y2 - y1), flipV: y2 < y1, flipH: x2 < x1,
        line: {color, width, dashType, endArrowType: arrow ? 'triangle' : 'none', beginArrowType: 'none'}});
    const table = (headers, rows, xs, widths, y, step, config = {}) => {
      headers.forEach((cell, i) => label(cell, xs[i], y, widths[i], 0.4, {fontSize: config.headerSize ?? 16, bold: true, color: C.accent3}));
      rows.forEach((row, j) => {
        const yy = y + 0.52 + j * step;
        row.forEach((cell, i) => text(String(cell), xs[i], yy, widths[i], step - 0.03,
          {fontSize: config.size ?? 20, bold: i === 0, color: i === 0 ? C.text1 : C.text2}));
      });
    };
    const ciChart = (rows, box, title) => {
      const points = ciPlotData(rows);
      if (!points.length) { text('没有可绘制的配对区间', box.x + 0.15, box.y + box.h / 2 - 0.25, box.w - 0.30, 0.5); return; }
      const lo = Math.min(0, ...points.flatMap(r => [r.low, r.value])), hi = Math.max(0, ...points.flatMap(r => [r.high, r.value]));
      const magnitude = hi - lo || 1, base = 10 ** Math.floor(Math.log10(magnitude / 4));
      const step = [1, 2, 5, 10].map(v => v * base).find(v => v >= magnitude / 4) ?? 10 * base;
      const labels = points.map(r => r.label);
      slide.addChart(pres.ChartType.line, [
        {name: '配对均值差（百分点）', labels: [...labels], values: points.map(r => r.value)},
        {name: '区间锚点（非第二组效果）', labels: [...labels], values: points.map(r => r.anchor)},
      ], {...box, objectName: title, altText: `${title}；${rows.map(r => `${r.label} ${estimate(r)}，n=${r.n}`).join('；')}`,
        lang: 'zh-CN', chartColors: [C.accent2, C.accent3], lineSize: 0, lineDataSymbol: 'circle', lineDataSymbolSize: 10,
        lineDataSymbolLineSize: 1, lineDataSymbolLineColor: C.text1, showTitle: false, showValue: false, showLegend: false,
        valAxisMinVal: Math.floor((lo - magnitude * 0.07) / step) * step, valAxisMaxVal: Math.ceil((hi + magnitude * 0.07) / step) * step,
        valAxisMajorUnit: step, valAxisLabelFormatCode: step < 0.0001 ? '0.0E+00' : '0.####', catAxisLabelPos: 'low',
        catAxisLabelFontFace: '+mn-lt', valAxisLabelFontFace: '+mn-lt', dataLabelFontFace: '+mn-lt',
        catAxisLabelColor: C.text1, valAxisLabelColor: C.text2, valAxisLabelFontSize: 14, catAxisLabelFontSize: 14,
        catAxisLineShow: true, catAxisLineColor: C.text2, catAxisLineSize: 1.1, valAxisLineShow: false,
        valGridLine: {color: theme.colors.accent6, size: 0.65}, catGridLine: {style: 'none'}, showCatName: false});
      charts.push({slide: p.id, points});
    };
    switch (p.id) {
      case 1: {
        head('研究对象', 0.72, 2.46, 4.3);
        text('共享卫星接入时间\n也共享网关出口', 0.72, 3.10, 5.25, 1.58, {fontSize: 29, bold: true, valign: 'top'});
        text('判断依据：低分位用户满足率\n与关键业务连续性', 0.72, 5.04, 5.55, 1.05);
        const x = 6.48, x2 = 9.2;
        node('终端甲', x, 2.40, 1.85, 0.72); node('终端乙', x, 4.66, 1.85, 0.72);
        node('卫星 A', x2, 2.40, 1.5, 0.72); node('卫星 B', x2, 4.66, 1.5, 0.72);
        node('网关', 11.26, 3.52, 1.32, 0.76, C.accent1, C.accent3);
        edge(x + 1.85, 2.76, x2, 2.76); edge(x + 1.85, 5.02, x2, 5.02);
        edge(x2 + 1.5, 2.78, 11.26, 3.80); edge(x2 + 1.5, 5.02, 11.26, 4.00);
        label('路径示意；不是轨道地图', 6.48, 5.76, 6, 0.38);
        foot('低轨星地网络｜多终端离散时间仿真'); break;
      }
      case 2: {
        node('终端', 0.82, 2.42, 1.50, 1.0); node('卫星', 5.72, 2.42, 1.50, 1.0); node('网关', 10.92, 2.42, 1.50, 1.0);
        edge(2.32, 2.92, 5.72, 2.92); edge(7.22, 2.92, 10.92, 2.92);
        label('接入链路', 3.10, 2.18, 2.28, 0.42); label('直连馈电', 8.26, 2.18, 2.30, 0.42);
        head('卫星按时间记账', 0.84, 4.04, 5.64);
        text('传 x bit，需占 x / R 秒\n扣除背景负载和准备预留', 0.84, 4.79, 5.67, 1.12);
        head('网关按数据量记账', 7.02, 4.04, 5.42);
        text('不同卫星也会争同一出口\n一段内最多发送 C × Δt bit', 7.02, 4.79, 5.52, 1.12);
        foot('机制图｜R 为接入速率（bit/s），C 为网关容量（bit/s）；不建模星间中继'); break;
      }
      case 3: {
        table(['固定原文', '它研究的耦合', '与本实验的距离'], view.refs.map((r, i) => [
          refShort[i], r.status === 'available' ? sourceLabel[i] : '原文未取得', r.status === 'available' ? scopeLabel[i] : '不据摘要比较方法',
        ]), [0.70, 3.68, 8.05], [2.88, 4.20, 4.50], 1.82, 0.79);
        text('比较机制与信息假设，不跨论文搬用吞吐或切换耗时。', 0.70, 5.86, 11.85, 0.49, {fontSize: 22, bold: true});
        foot('原文：preho · park · capacity · mcs｜准确版次、论文状态、原文入口见附录'); break;
      }
      case 4: {
        head('一秒内，两人各需 0.6 秒、64 kbit', 0.72, 1.76, 10.9);
        node('受限终端', 0.75, 2.73, 2.15, 0.78); node('灵活终端', 0.75, 4.74, 2.15, 0.78);
        node('路径 A', 5.15, 2.73, 1.90, 0.78, C.accent1, C.accent3); node('路径 B', 5.15, 4.74, 1.90, 0.78, C.accent1, C.accent3);
        edge(2.90, 3.12, 5.15, 3.12); edge(2.90, 5.13, 5.15, 5.13);
        edge(2.90, 4.94, 5.15, 3.33, {color: C.text2, dashType: 'dash', width: 1.3});
        head('同时挤进 A', 8.0, 2.43, 4.50);
        text('1.2 秒 > 0.8 秒\n128 kbit > 100 kbit', 8.0, 3.07, 4.63, 1.20, {fontSize: 24});
        head('分去 A、B', 8.0, 4.52, 4.50); text('各付一份，两账都够', 8.0, 5.18, 4.70, 0.54);
        foot('确定性反例，不是测试集测量｜实线：可行联合分配；虚线：灵活终端的另一候选'); break;
      }
      case 5: {
        const stages = ['共同快照', '批量提案', '准入 / 预留', '确认 / 调度'];
        stages.forEach((s, i) => { const x = 0.72 + 3.14 * i; node(s, x, 1.96, 2.42, 0.84);
          if (i < 3) edge(x + 2.42, 2.38, x + 3.14, 2.38); });
        head('一次先连后断（MBB）的资源时间轴', 0.72, 3.36, 11.85);
        const yy = 4.49, a = 3.00, b = 7.42, c = 8.40, d = 12.32;
        text('旧路径', 0.74, yy - 0.13, 1.8, 0.52); text('新路径', 0.74, yy + 0.66, 1.8, 0.52);
        shape(T.rect, '旧路径实际服务', a, yy, b - a, 0.36, C.accent2);
        shape(T.rect, '目标预留，不能重复交付', a, yy + 0.80, b - a, 0.36, C.background2, C.accent3);
        shape(T.rect, '确认后的模型中断', b, yy + 0.80, c - b, 0.36, C.background1, C.text2);
        shape(T.rect, '新路径实际服务', c, yy + 0.80, d - c, 0.36, C.accent2);
        label('提出并预留', a, 5.82, 2.55, 0.40); label('确认', b - 0.48, 5.82, 1.16, 0.40); label('恢复服务', c, 5.82, 2.35, 0.40);
        foot('示意非等比例｜深色为可服务时段，浅色为目标预留；确认失败时不把目标记为已服务'); break;
      }
      case 6: {
        head('从一步动作到短期承诺', 0.70, 1.78, 5.75);
        node('当前', 0.76, 3.33, 1.30, 0.78); node('A / 全量', 3.44, 2.72, 2.03, 0.72);
        node('B / 关键', 3.44, 4.08, 2.03, 0.72); edge(2.06, 3.72, 3.44, 3.10); edge(2.06, 3.72, 3.44, 4.44);
        label('也可保持、脱离，再接入', 0.74, 5.24, 5.38, 0.45);
        head('在双容量内联合选列', 6.59, 1.78, 5.93);
        const tiers = [['1', '先保关键业务交付'], ['2', '再抬高最低累计满足率'], ['3', '按欠账与代价分普通服务']];
        tiers.forEach(([n, s], i) => { text(n, 6.65, 2.68 + i * 0.82, 0.60, 0.56, {fontSize: 28, color: C.accent3, bold: true});
          text(s, 7.39, 2.68 + i * 0.82, 5.20, 0.56); });
        text('32 个联合样本 → 经验保守预算', 6.62, 5.26, 5.95, 0.58, {fontSize: 20, bold: true});
        foot(`首步执行，滚动重算｜验证冻结 H=${view.frozen.horizon_steps}、K=${view.frozen.candidate_limit}、q=${view.frozen.risk_quantile}；不是硬机会约束`); break;
      }
      case 7: {
        const blocks = [['验证', '101–105', '选参数和最强基线'], ['校准', '201–210', '冻结联合创新库'], ['盲测', '3001–3010', '各策略共享外生输入']];
        blocks.forEach(([name, seed, use], i) => { const x = 0.74 + i * 4.21;
          head(name, x, 1.76, 3.50); text(seed, x, 2.44, 3.53, 0.71, {fontSize: 32, bold: true});
          text(use, x, 3.42, 3.82, 0.58, {fontSize: 20}); if (i < 2) edge(x + 3.27, 2.84, x + 3.92, 2.84); });
        text('5 个场景  ×  32 个终端  ×  600 秒  ·  6 种策略', 0.74, 4.54, 11.87, 0.82, {fontSize: 26, bold: true});
        text(`同种子内先对场景等权；与验证选出的“${view.baseName}”配对。`, 0.74, 5.61, 11.83, 0.54, {fontSize: 21});
        foot('合成主实验 paper｜终端、微步不是独立重复；10,000 次种子块重抽样'); break;
      }
      case 8: {
        head('总体配对差（百分点）', 0.68, 1.61, 5.35);
        ciChart(view.paperStats, {x: 0.68, y: 2.18, w: 5.12, h: 2.79}, '合成五场景总体配对差及 95% 区间');
        view.paperStats.forEach((s, i) => label(`${s.label}  ${estimate(s)}  ·  n=${s.n}/${s.expected}`, 0.72, 5.14 + i * 0.45, 5.51, 0.42, {fontSize: 14}));
        head('预注册门槛｜首次云端', 6.12, 1.61, 6.48);
        table(['检验量', '观测值', '须满足', '判定'], view.outcomes.map(g => [g.label, g.display, `${g.operator} ${num(g.threshold)}`, g.status]),
          [6.13, 8.58, 9.95, 11.41], [2.40, 1.31, 1.40, 1.25], 2.27, 0.54, {size: 16, headerSize: 15});
        label('前两行为百分点，接着两行为 %，末行为秒。\n下界 / 上界指配对 95% CI 的端点。', 6.15, 5.70, 6.36, 0.68, {fontSize: 15});
        foot(`paper｜风险感知协同 − ${view.baseName}；p10 越高越好，关键损失越低越好`); break;
      }
      case 9: {
        head('机制消融：p10 差（百分点）', 0.68, 1.58, 6.05);
        ciChart(view.abStats, {x: 0.68, y: 2.15, w: 5.92, h: 2.57}, '热点与共同雨衰的消融配对差及 95% 区间');
        view.abStats.forEach((s, i) => label(`${s.label}  ${estimate(s)}  ·  n=${s.n}/${s.expected}`, 0.70, 4.82 + i * 0.42, 5.98, 0.38, {fontSize: 14}));
        if (e.timing_followup) {
          const t = e.timing_followup;
          head('优化版规划 p95（秒）', 6.98, 1.60, 5.55);
          table(['实测范围', 'p95'], [[`新云端｜完整 ${t.cloud_cases} 组`, t.cloud_gate.value.toFixed(2)],
            [`笔记本｜已完成 ${t.laptop_cases} 组`, t.laptop_p95_s.toFixed(2)]],
            [7.0, 11.05], [3.94, 1.53], 2.10, 0.45, {size: 18});
          label(`完整复测：p95 < ${t.cloud_gate.threshold} 秒门槛${t.cloud_gate.status === 'failed' ? '未通过' : '通过'}。`, 7.0, 3.47, 5.55, 0.31);
          head('条件估算', 6.98, 3.91, 5.55);
          text(`${t.estimated_p95_s.toFixed(2)} 秒   ｜   ${view.estimateComparison}`, 7.0, 4.43, 5.59, 0.51,
            {fontSize: 21, bold: true});
          label(`同一负载，假定规划速度为新云端的 ${t.assumed_speedup.toFixed(2)} 倍。`, 7.0, 5.03, 5.55, 0.38, {fontSize: 15});
          label('冻结 TLE：只替换轨道；分时段数据见讲稿。', 7.0, 5.68, 5.55, 0.42, {fontSize: 15});
        } else {
          head('固定快照：整次决策 p95', 6.98, 1.60, 5.55);
          text(`${num(view.timing[0].p95)} → ${num(view.timing[1].p95)} ms`, 7.0, 2.19, 5.59, 0.57, {fontSize: 25, bold: true});
          label(`U：8 → 64；H=6，K=4；各 n=${view.timing[0].n} 次计时`, 7.0, 2.83, 5.60, 0.52);
          head('冻结 TLE：p10 差（百分点）', 6.98, 3.52, 5.64, 0.56);
          view.tleStats.forEach((s, i) => label(`${s.label}：${estimate(s)}  ·  n=${s.n}/${s.expected}`, 7.0, 4.19 + i * 0.44, 5.62, 0.43, {fontSize: 15}));
          text(`热点 3001：确认失败 ${view.failure.confirmation_failure_count} 次\n容量拒绝 ${view.failure.capacity_rejection_count} 次`, 7.0, 5.22, 5.60, 0.96, {fontSize: 19});
        }
        foot(e.timing_followup ? '左：消融 − 完整，配对 95% CI｜右：规划为预测 + 选择墙钟；换算不改变实测判定'
          : `误差棒与方括号：配对 95% CI｜左：消融 − 完整，热点与雨衰等权｜右：风险 − ${view.baseName}，仅轨道取自 TLE`); break;
      }
      case 10: {
        head('可以核对', 0.70, 1.86, 4.20); text('选择、准入、交付\n分三处留下记录。', 0.70, 2.43, 4.40, 1.05);
        head('仍需检验', 0.70, 3.95, 4.20); text('有遥测延迟时，原来的\n保守预算还够不够？', 0.70, 4.53, 4.60, 1.18);
        const w = 6.89, h = w * screenshot.height / screenshot.width;
        slide.addImage({data: screenshot.data, x: 5.68, y: 1.59, w, h, altText: `真实回放界面；记录 ${e.ui.run_id}，策略 ${e.ui.policy_id}`, objectName: '经清单校验的工作台回放'});
        label('实际工作台回放；不是研究结果图', 5.70, 6.01, 6.83, 0.41);
        foot(`演示入口｜已保存回放 ${e.ui.run_id.slice(0, 12)} · ${e.ui.policy_id}`); break;
      }
      case 11: {
        head('同一事件段 Δt', 0.70, 2.13, 5.64);
        text('卫星：Σ (x / R) + 预留秒数\n　　　 ≤ (1 − b) × Δt', 0.71, 2.84, 5.93, 1.05);
        text('网关：Σ x + 预留比特\n　　　 ≤ C × Δt', 0.71, 4.23, 5.93, 1.05);
        head('同一批次的业务', 7.02, 2.13, 5.53);
        text('生成 = 交付 + 丢弃 + 待送', 7.03, 2.83, 5.52, 0.81, {bold: true, fontSize: 20});
        text('小图可逐列穷举三级目标；\n被剪掉的路径不在证明内。', 7.03, 4.15, 5.50, 1.23, {fontSize: 20});
        foot('x：已交付 bit，R：接入 bit/s，b：背景占比，C：网关 bit/s｜模型守恒 ≠ 对实际运营网络的最优证明'); break;
      }
      case 12: {
        label(`风险感知协同 − ${view.baseName}；绝对差和配对 95% CI 均以百分点计。`, 0.70, 1.98, 11.9, 0.43);
        table(['探索性场景', 'p10 满足率差  [95% CI]', '关键损失差  [95% CI]', 'n¹'],
          view.perScene.map(s => [s.label, estimate(s.p10), estimate(s.loss), `${s.p10.n} / ${s.loss.n}`]),
          [0.70, 3.04, 7.12, 11.53], [2.24, 4.04, 4.34, 1.12], 2.63, 0.55, {size: 17, headerSize: 16});
        label('¹ 两项分别给出有效配对种子数。总体先按种子对五场景取均值，不对上述区间取均值。', 0.70, 5.99, 11.86, 0.42, {fontSize: 15});
        foot('paper / statistics｜零需求用户不进入满足率；无时延样本或相对差无定义时不补零'); break;
      }
      case 13: {
        const m = e.profiles.paper.manifest;
        head('复核已保存的实验', 0.70, 2.11, 6.28);
        text('uv run paph replay \\\n  artifacts/benchmarks/paper --verify', 0.70, 2.79, 6.34, 1.09, {fontSize: 20});
        text('不重新求解，也不重抽种子。\n--rerun 是另一项操作。', 0.70, 4.41, 6.09, 1.05, {fontSize: 20});
        head('来源标识（哈希前 12 位）', 7.20, 2.11, 5.40);
        table(['对象', '版本 / SHA-256'], [['Python', m.environment.python], ['数值代码', m.code_hash.slice(0, 12)],
          ['校准包¹', m.calibration_hash.slice(0, 12)], ['主清单', e.profiles.paper.manifest_sha256.slice(0, 12)]],
          [7.21, 9.25], [1.94, 3.28], 2.84, 0.50, {size: 17, headerSize: 15});
        label(`TLE 身份：${e.tle.dataset_id}`, 7.21, 5.65, 5.38, 0.44);
        foot('¹ 校准 predictor.json 指纹绑定创新块；完整依赖与哈希见清单。字体：Noto Serif CJK SC / Noto Sans CJK SC'); break;
      }
      case 14: {
        view.refs.forEach((r, i) => {
          const y = 2.02 + i * 1.03;
          text(`${String(i + 1).padStart(2, '0')}  ${refShort[i]}`, 0.70, y + 0.06, 3.0, 0.53, {fontSize: 19, bold: true, color: C.accent3});
          text(r.title, 3.84, y, 8.74, 0.60, {fontSize: 15.5, bold: true, valign: 'middle'});
          const access = r.original_verification === 'source_workspace_receipt' ? '原文链接；本机仅核对归档凭据' : r.status === 'available' ? '原文入口' : '原文未取得，保留入口';
          const meta = `${r.authors[0]}${r.authors.length > 1 ? ' 等' : ''} · ${r.year} · ${r.version} · ${access}`;
          label(meta, 3.84, y + 0.61, 8.74, 0.31, {fontSize: 13, hyperlink: {url: r.landing_url, tooltip: r.url}});
        });
        foot('引用固定版本，预印本不等同于已录用论文｜完整作者、发表状态、原文定位与许可：references/manifest.json'); break;
      }
      default: throw new Error(`Unexpected slide: ${p.id}`);
    }
    slide.addNotes(p.notes);
  }
  return charts;
}
