interface Props {
  kicker: string;
  title: string;
  desc?: string;
}

export default function SectionHead({ kicker, title, desc }: Props) {
  return (
    <div className="section-head">
      <span className="kicker">{kicker}</span>
      <h2>{title}</h2>
      {desc && <p>{desc}</p>}
    </div>
  );
}
