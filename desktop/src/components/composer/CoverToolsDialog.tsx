import { useEffect, useRef, useState } from "react";
import { Check, Crop, Film, ImagePlus, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { TabsBar } from "@/components/ui/tabs";
import { sauApi, type MediaFileInfo } from "@/lib/api";
import type { CoverRatioKey } from "@/components/composer/draftStorage";

const TARGET_SPECS: Array<{ key: CoverRatioKey; label: string; width: number; height: number; hint: string }> = [
  { key: "16:9", label: "16:9 横版", width: 1280, height: 720, hint: "B 站 / YouTube / 爱奇艺 / 头条" },
  { key: "4:3", label: "4:3 横版", width: 1200, height: 900, hint: "抖音横版 / B 站 / 小红书" },
  { key: "3:4", label: "3:4 竖版", width: 900, height: 1200, hint: "抖音 / 视频号 / 快手" },
  { key: "1:1", label: "1:1 方形", width: 1400, height: 1400, hint: "小宇宙播客单集封面" },
];

async function renderCroppedBlob(
  img: HTMLImageElement,
  targetW: number,
  targetH: number,
  focusX: number,
  focusY: number,
): Promise<Blob> {
  const canvas = document.createElement("canvas");
  canvas.width = targetW;
  canvas.height = targetH;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("浏览器不支持画布裁剪");

  const srcW = img.naturalWidth;
  const srcH = img.naturalHeight;
  const targetRatio = targetW / targetH;
  const srcRatio = srcW / Math.max(1, srcH);

  let cropW = srcW;
  let cropH = srcH;
  if (srcRatio > targetRatio) {
    cropW = srcH * targetRatio;
  } else {
    cropH = srcW / targetRatio;
  }
  const maxX = Math.max(0, srcW - cropW);
  const maxY = Math.max(0, srcH - cropH);
  const sx = maxX * (focusX / 100);
  const sy = maxY * (focusY / 100);

  ctx.drawImage(img, sx, sy, cropW, cropH, 0, 0, targetW, targetH);
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("生成裁剪图片失败"))),
      "image/png",
      0.92,
    );
  });
}

export function CoverToolsDialog({
  open,
  onClose,
  videoPreviewUrl,
  videoPath,
  initialImageUrl,
  onApplyCovers,
}: {
  open: boolean;
  onClose: () => void;
  videoPreviewUrl: string | null;
  videoPath?: string | null;
  initialImageUrl: string | null;
  onApplyCovers: (
    updates: Partial<Record<CoverRatioKey, { info: MediaFileInfo; previewUrl: string }>>,
  ) => void;
}) {
  const [tab, setTab] = useState<"crop" | "frame">((videoPreviewUrl || videoPath) && !initialImageUrl ? "frame" : "crop");
  const [sourceUrl, setSourceUrl] = useState<string | null>(initialImageUrl);
  const [sourceName, setSourceName] = useState("cover");
  const [captureSec, setCaptureSec] = useState(1);
  const [capturingBackendFrame, setCapturingBackendFrame] = useState(false);
  const [focusMap, setFocusMap] = useState<Record<CoverRatioKey, { x: number; y: number }>>({
    "16:9": { x: 50, y: 50 },
    "4:3": { x: 50, y: 50 },
    "3:4": { x: 50, y: 50 },
    "1:1": { x: 50, y: 50 },
  });
  const [enabledSlots, setEnabledSlots] = useState<Record<CoverRatioKey, boolean>>({
    "16:9": true,
    "4:3": true,
    "3:4": true,
    "1:1": false,
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (open) {
      setError(null);
      if (initialImageUrl) setSourceUrl(initialImageUrl);
    }
  }, [initialImageUrl, open]);

  const handlePickSource = (file: File) => {
    const url = URL.createObjectURL(file);
    setSourceUrl(url);
    setSourceName(file.name.replace(/\.[^.]+$/, "") || "cover");
    setTab("crop");
  };

  const handleOpenSourcePicker = async () => {
    try {
      const res = await sauApi.pickLocalFiles({
        multiple: false,
        title: "选择封面原图",
        extensions: ["jpg", "jpeg", "png", "webp"],
      });
      if (res.supported) {
        if (res.cancelled || res.paths.length === 0) return;
        const p = res.paths[0];
        const url = await sauApi.fetchMediaBlobUrl(p);
        if (!url) {
          setError("无法读取所选图片文件");
          return;
        }
        const fname = p.split(/[\\/]/).pop() || "cover";
        setSourceUrl(url);
        setSourceName(fname.replace(/\.[^.]+$/, "") || "cover");
        setTab("crop");
        setError(null);
        return;
      }
    } catch {
      // Fall back to hidden browser file input below
    }
    fileInputRef.current?.click();
  };

  const handleCaptureFrame = () => {
    const v = videoRef.current;
    if (!v || v.videoWidth === 0 || v.videoHeight === 0) {
      setError("视频尚未加载完成，请先拖动进度条后再试");
      return;
    }
    const canvas = document.createElement("canvas");
    canvas.width = v.videoWidth;
    canvas.height = v.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(v, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/png");
    setSourceUrl(dataUrl);
    setSourceName(`frame_${Math.floor(v.currentTime)}s`);
    setTab("crop");
    setError(null);
  };

  const handleCaptureBackendFrame = async () => {
    if (!videoPath) return;
    setCapturingBackendFrame(true);
    setError(null);
    try {
      const url = await sauApi.fetchVideoThumbBlobUrl(videoPath, { at: captureSec, width: 960 });
      if (!url) {
        setError("未能从本机视频抽取画面（请确认本机已安装 ffmpeg 且视频文件未被移动）");
        return;
      }
      setSourceUrl(url);
      setSourceName(`frame_${Math.round(captureSec)}s`);
      setTab("crop");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCapturingBackendFrame(false);
    }
  };

  const handleConfirmGenerate = async () => {
    if (!sourceUrl) return setError("请先上传一张封面原图，或从视频截取一帧");
    const chosen = TARGET_SPECS.filter((s) => enabledSlots[s.key]);
    if (chosen.length === 0) return setError("请至少勾选一个要生成的比例");

    setBusy(true);
    setError(null);
    try {
      const img = new Image();
      img.crossOrigin = "anonymous";
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("读取源图片失败"));
        img.src = sourceUrl;
      });

      const updates: Partial<Record<CoverRatioKey, { info: MediaFileInfo; previewUrl: string }>> = {};
      for (const spec of chosen) {
        const focus = focusMap[spec.key];
        const blob = await renderCroppedBlob(img, spec.width, spec.height, focus.x, focus.y);
        const safeRatio = spec.key.replace(":", "x");
        const file = new File([blob], `${sourceName}_${safeRatio}.png`, { type: "image/png" });
        const info = await sauApi.intakeMediaFile(file);
        const previewUrl = URL.createObjectURL(blob);
        updates[spec.key] = { info, previewUrl };
      }
      onApplyCovers(updates);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="封面裁剪与视频抽帧"
      description="一张原图同时生成 16:9、4:3、3:4 三种比例封面，可拖动滑块调整主体位置避免裁掉文字。"
      maxWidthClass="max-w-3xl"
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <TabsBar
            layoutId="cover-tool-tab"
            value={tab}
            onChange={(v) => setTab(v as "crop" | "frame")}
            options={[
              { value: "crop", label: "多比例裁剪预览" },
              { value: "frame", label: "从视频截帧" },
            ]}
          />
          <div>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) handlePickSource(f);
                e.target.value = "";
              }}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void handleOpenSourcePicker()}
            >
              <ImagePlus className="h-3.5 w-3.5" />
              更换原图
            </Button>
          </div>
        </div>

        {tab === "frame" ? (
          <div className="space-y-3 rounded-xl border border-border bg-surface-subtle/50 p-4">
            {videoPreviewUrl ? (
              <>
                <video
                  ref={videoRef}
                  src={videoPreviewUrl}
                  controls
                  className="max-h-72 w-full rounded-lg bg-black"
                />
                <div className="flex justify-end">
                  <Button type="button" size="sm" onClick={handleCaptureFrame}>
                    <Film className="h-3.5 w-3.5" />
                    截取当前画面作为原图
                  </Button>
                </div>
              </>
            ) : videoPath ? (
              <div className="space-y-3 py-4 text-center">
                <Film className="mx-auto h-7 w-7 text-muted-foreground" />
                <p className="text-xs text-muted-foreground">
                  已检测到本机恢复的视频文件，可输入时间点并通过内置抽帧引擎抓取高清封面原图。
                </p>
                <div className="mx-auto flex max-w-xs items-center justify-center gap-2 text-xs">
                  <label htmlFor="backend-frame-sec" className="text-muted-foreground">
                    时间点（秒）
                  </label>
                  <input
                    id="backend-frame-sec"
                    type="number"
                    min={0}
                    step={0.5}
                    value={captureSec}
                    onChange={(e) => setCaptureSec(Math.max(0, Number(e.target.value) || 0))}
                    className="h-8 w-20 rounded-md border border-input bg-background px-2 text-center text-xs tabular-nums"
                  />
                  <Button
                    type="button"
                    size="sm"
                    disabled={capturingBackendFrame}
                    onClick={() => void handleCaptureBackendFrame()}
                  >
                    {capturingBackendFrame ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Film className="h-3.5 w-3.5" />
                    )}
                    抓取画面
                  </Button>
                </div>
              </div>
            ) : (
              <div className="py-10 text-center text-xs text-muted-foreground">
                当前未检测到可用视频文件，请先在编辑页选择视频，或点击「更换原图」上传封面图片。
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-4">
            {!sourceUrl ? (
              <div className="rounded-xl border-2 border-dashed border-border bg-surface-subtle/40 py-12 text-center">
                <Crop className="mx-auto mb-2 h-6 w-6 text-muted-foreground" />
                <p className="text-xs text-muted-foreground">还没有原图，请上传图片或切换到「从视频截帧」</p>
                <Button
                  type="button"
                  size="sm"
                  className="mt-3"
                  onClick={() => void handleOpenSourcePicker()}
                >
                  选择图片
                </Button>
              </div>
            ) : (
              <div className="grid gap-4 md:grid-cols-3">
                {TARGET_SPECS.map((spec) => {
                  const checked = enabledSlots[spec.key];
                  const focus = focusMap[spec.key];
                  const aspectClass =
                    spec.key === "16:9"
                      ? "aspect-video"
                      : spec.key === "4:3"
                        ? "aspect-[4/3]"
                        : "aspect-[3/4]";
                  return (
                    <div
                      key={spec.key}
                      className={`rounded-xl border p-3 transition-colors ${
                        checked ? "border-primary/50 bg-card" : "border-border bg-muted/40 opacity-60"
                      }`}
                    >
                      <div className="mb-2 flex items-center justify-between gap-2">
                        <button
                          type="button"
                          onClick={() =>
                            setEnabledSlots((prev) => ({ ...prev, [spec.key]: !prev[spec.key] }))
                          }
                          className="inline-flex items-center gap-1.5 text-xs font-medium"
                        >
                          <span
                            className={`flex h-4 w-4 items-center justify-center rounded border ${
                              checked
                                ? "border-primary bg-primary text-primary-foreground"
                                : "border-border bg-background"
                            }`}
                          >
                            {checked && <Check className="h-3 w-3" />}
                          </span>
                          <span>{spec.label}</span>
                        </button>
                        <span className="text-[10px] text-muted-foreground">{spec.hint}</span>
                      </div>

                      <div className={`relative w-full overflow-hidden rounded-lg bg-muted ${aspectClass}`}>
                        <img
                          src={sourceUrl}
                          alt={spec.label}
                          className="h-full w-full object-cover"
                          style={{ objectPosition: `${focus.x}% ${focus.y}%` }}
                        />
                      </div>

                      <div className="mt-2.5 space-y-1.5 text-[11px] text-muted-foreground">
                        <label className="flex items-center justify-between gap-2">
                          <span>左右位置</span>
                          <input
                            type="range"
                            min={0}
                            max={100}
                            value={focus.x}
                            onChange={(e) =>
                              setFocusMap((prev) => ({
                                ...prev,
                                [spec.key]: { ...prev[spec.key], x: Number(e.target.value) },
                              }))
                            }
                            className="w-24 accent-primary"
                          />
                        </label>
                        <label className="flex items-center justify-between gap-2">
                          <span>上下位置</span>
                          <input
                            type="range"
                            min={0}
                            max={100}
                            value={focus.y}
                            onChange={(e) =>
                              setFocusMap((prev) => ({
                                ...prev,
                                [spec.key]: { ...prev[spec.key], y: Number(e.target.value) },
                              }))
                            }
                            className="w-24 accent-primary"
                          />
                        </label>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {error && (
          <div className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">
            {error}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <Button type="button" variant="outline" onClick={onClose}>
            取消
          </Button>
          <Button
            type="button"
            disabled={busy || !sourceUrl}
            onClick={() => void handleConfirmGenerate()}
          >
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            生成并填入所选比例封面
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
