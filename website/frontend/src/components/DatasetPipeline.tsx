const STEPS = [
  {
    title: "知识源接入",
    notes: ["白皮书／既有题库", "领域语料"],
    icon: "M5 3h13l5 5v17H5z M18 3v6h5 M9 13h10 M9 18h10",
  },
  {
    title: "知识原子化",
    notes: ["抽取逐字证据", "SHA1 锚定原文"],
    icon: "M4 4h20v6H4z M14 10v5 M7 18v-3h14v3 M3 18h8v7H3z M17 18h8v7h-8z",
  },
  {
    title: "问题合成",
    notes: ["C1–C5 五种策略", "扩展为 10 倍候选"],
    icon: "M4 11h6v6H4z M10 14h5 M15 6v16 M15 6h8 M15 14h8 M15 22h8 M23 3v6 M23 11v6 M23 19v6",
  },
  {
    title: "反幻觉质检",
    notes: ["六层防线逐层筛选", "核对候选题与证据"],
    icon: "M3 4h22l-8 9v8l-6 3V13z M6 8h16",
  },
  {
    title: "组合评测",
    notes: ["Model × Harness", "生成矩阵化结果"],
    icon: "M3 5h22v19H3z M3 11h22 M11 11v13 M11 17h14 M15 20l2 2 4-4",
  },
] as const;

function FlowDiagram({ compact = false }: { compact?: boolean }) {
  const width = compact ? 360 : 1000;
  const height = compact ? 558 : 231;
  const frame = compact ? { start: 24, pitch: 104, card: 281 } : { start: 22, pitch: 194, card: 180 };
  const description = STEPS.map(({ title, notes }) => `${title}，${notes.join("，")}`).join("。");

  return (
    <svg
      className={compact ? "dataset-flow-mobile" : "dataset-flow-wide"}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="评测题构造流程"
    >
      <desc>{description}</desc>
      <rect className="dataset-flow-frame" x="1" y="1" width={width - 2} height={height - 2} rx="14" />
      {STEPS.map(({ title, notes, icon }, index) => {
        const offset = frame.start + index * frame.pitch;
        const end = index === STEPS.length - 1;
        const x = compact ? 61 : offset;
        const y = compact ? offset : 69;
        const stepX = compact ? 30 : x + 18;
        const stepY = compact ? y + 44 : 40;
        const labelX = x + (compact ? 64 : 16);
        const labelY = y + (compact ? 32 : 70);
        const arrow = compact
          ? `M${stepX - 4} ${stepY + 52}l4 4 4-4`
          : `M${stepX + 96} ${stepY - 4}l4 4-4 4`;

        return (
          <g key={title} className={end ? "dataset-flow-final" : undefined}>
            {!end && (
              <g className="dataset-flow-line">
                <path d={`M${stepX} ${stepY}${compact ? "v" : "h"}${frame.pitch - 14}`} />
                <path d={arrow} />
              </g>
            )}
            <path className="dataset-flow-tick" d={compact
              ? `M${stepX + 14} ${stepY}H${x}`
              : `M${stepX} ${stepY + 14}V${y}`} />
            <circle className="dataset-flow-step" cx={stepX} cy={stepY} r="14" />
            <text className="dataset-flow-number" x={stepX} y={stepY} textAnchor="middle" dominantBaseline="central">
              {String(index + 1).padStart(2, "0")}
            </text>
            <rect className="dataset-flow-card" x={x} y={y} width={frame.card} height={compact ? 88 : 139} rx="9" />
            <rect className="dataset-flow-icon-bg" x={x + 15} y={y + 15} width="34" height="34" rx="7" />
            <path className="dataset-flow-icon" transform={`translate(${x + 21} ${y + 21}) scale(.8)`} d={icon} />
            <text className="dataset-flow-title" x={labelX} y={labelY}>{title}</text>
            <text className="dataset-flow-notes" x={labelX} y={labelY + (compact ? 21 : 25)}>
              {notes.map((note, line) => (
                <tspan key={note} x={labelX} dy={line ? 18 : 0}>{note}</tspan>
              ))}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export default function DatasetPipeline() {
  return (
    <figure className="dataset-flow">
      <FlowDiagram />
      <FlowDiagram compact />
    </figure>
  );
}
