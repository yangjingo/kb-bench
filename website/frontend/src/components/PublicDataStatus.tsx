export default function PublicDataStatus({ label, failed, retry }: {
  label: string;
  failed: boolean;
  retry: () => void;
}) {
  return failed
    ? <div className="public-data-status" role="alert"><span>暂时无法加载{label}</span>
      <button type="button" className="chip" onClick={retry}>重试</button></div>
    : <p className="public-data-status" role="status">正在加载{label}…</p>;
}
