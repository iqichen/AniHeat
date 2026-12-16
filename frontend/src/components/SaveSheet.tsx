import { useEffect, useMemo, useState, type ReactNode } from "react";
import BottomSheet from "../ui/BottomSheet"
import { canShareImage, downloadBlob, isIOS, shareBlob } from "../lib/saveImage";

type Saved = { blob: Blob; filename: string; status: "downloaded" | "wechat" };

/**
 * 下载图片：点按先真下载，然后弹一个小面板，可以再「分享」（支持带文件分享的浏览器才有）。
 * 微信里下载会被拦：面板里放这张图，提示长按保存。
 */
export function useImageSaver(): { save: (blob: Blob, filename: string) => "downloaded" | "wechat"; sheet: ReactNode } {
  const [saved, setSaved] = useState<Saved | null>(null);
  function save(blob: Blob, filename: string) {
    const status = downloadBlob(blob, filename);
    setSaved({ blob, filename, status });
    return status;
  }
  return { save, sheet: saved ? <SaveSheet saved={saved} onClose={() => setSaved(null)} /> : null };
}

function SaveSheet({ saved, onClose }: { saved: Saved; onClose: () => void }) {
  const { blob, filename, status } = saved;
  const url = useMemo(() => (status === "wechat" ? URL.createObjectURL(blob) : ""), [blob, status]);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const shareable = useMemo(() => canShareImage(blob, filename), [blob, filename]);
  const [note, setNote] = useState("");

  async function share() {
    const r = await shareBlob(blob, filename);
    if (r === "shared") onClose();
    else if (r === "failed") setNote("分享没成功，图片已经下载好了");
  }

  const text =
    status === "wechat"
      ? "微信里不能直接下载。请长按下面的图片保存到手机，或点右上角「···」选「在浏览器打开」后再下载。"
      : isIOS()
        ? `已开始下载「${filename}」。\niPhone 会存到「文件」App；想存进相册，点「分享」选「存储图像」。`
        : `已开始下载「${filename}」，可以在「下载」里找到。`;

  return <BottomSheet title="保存图片" onClose={onClose}>
    <p className="whitespace-pre-wrap">{text}</p>
    {url && <img src={url} alt="长按保存" className="mx-auto mt-3 max-h-[50dvh] rounded-lg" />}
    {note && <small>{note}</small>}
    <div className="mt-4 flex gap-2">
      <button className="action-quiet flex-1" onClick={onClose}>好的</button>
      {shareable && <button className="action-solid flex-1" onClick={share}>分享</button>}
    </div>
  </BottomSheet>
}
