import { useState } from "react";

interface Props {
  title: string;
  code: string;
}

export default function CodeBlock({ title, code }: Props) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };
  return (
    <div className="codeblock">
      <div className="cb-head">
        <span>{title}</span>
        <button className="copy-btn" onClick={copy}>
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre>{code}</pre>
    </div>
  );
}
