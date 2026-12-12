import { useState } from "react";

interface Props {
  title: string;
  code: string;
  copyText?: string;
  copyLabel?: string;
}

export function CopyButton({ text, label, className = "copy-btn" }: { text: string; label: string; className?: string }) {
  const [feedback, setFeedback] = useState("");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setFeedback("已复制");
    } catch {
      // Intranet HTTP sites may not have the Clipboard API.
      const input = document.createElement("textarea");
      input.value = text;
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.append(input);
      input.select();
      setFeedback(document.execCommand("copy") ? "已复制" : "请手动复制");
      input.remove();
    }
    setTimeout(() => setFeedback(""), 1500);
  };
  return <button type="button" className={className} onClick={copy}>{feedback || label}</button>;
}

export default function CodeBlock({ title, code, copyText = code, copyLabel = "复制" }: Props) {
  return (
    <div className="codeblock">
      <div className="cb-head">
        <span>{title}</span>
        <CopyButton text={copyText} label={copyLabel} />
      </div>
      <pre>{code}</pre>
    </div>
  );
}
