import { useState } from "react";

interface Props {
  title: string;
  code: string;
  copyText?: string;
  copyLabel?: string;
}

export default function CodeBlock({ title, code, copyText = code, copyLabel = "复制" }: Props) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    navigator.clipboard.writeText(copyText).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };
  return (
    <div className="codeblock">
      <div className="cb-head">
        <span>{title}</span>
        <button type="button" className="copy-btn" onClick={copy}>
          {copied ? "已复制" : copyLabel}
        </button>
      </div>
      <pre>{code}</pre>
    </div>
  );
}
