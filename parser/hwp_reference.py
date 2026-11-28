"""한글 프로그램(한글 2020 자동화)으로 원본을 열어 정답용 HTML/텍스트를 저장한다.

사용: python parser/hwp_reference.py <규정집 디렉터리> <출력 디렉터리> [파일 목록 txt]
 - <출력>/<파일명>.html : 한글이 저장한 HTML (표 구조 포함)
 - <출력>/<파일명>.txt  : 한글이 저장한 유니코드 텍스트
목록이 없으면 raw/ 아래 전체를 처리한다. 이미 저장된 파일은 건너뛴다.
"""
import sys
import time
from pathlib import Path

import win32com.client as win32


def open_hwp(visible=True):
    hwp = win32.gencache.EnsureDispatch("HWPFrame.HwpObject")
    try:
        hwp.XHwpWindows.Item(0).Visible = visible
    except Exception:  # noqa: BLE001
        pass
    return hwp


def save_reference(hwp, src, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(src).stem
    html, txt = out_dir / (stem + ".html"), out_dir / (stem + ".txt")
    if html.exists() and txt.exists():
        return "skip"
    fmt = "HWPX" if str(src).lower().endswith(".hwpx") else "HWP"
    if not hwp.Open(str(Path(src).resolve()), fmt, "forceopen:true;versionwarning:false"):
        return "open-failed"
    ok_html = hwp.SaveAs(str(html.resolve()), "HTML", "")
    ok_txt = hwp.SaveAs(str(txt.resolve()), "UNICODE", "")
    hwp.Clear(1)  # 저장 묻지 않고 문서 닫기
    return "ok" if ok_html and ok_txt else f"save-failed html={ok_html} txt={ok_txt}"


def main(src_dir, out_dir, list_file=None):
    src_dir, out_dir = Path(src_dir), Path(out_dir)
    if list_file:
        files = [src_dir / l.strip() for l in open(list_file, encoding="utf-8") if l.strip()]
    else:
        files = sorted(p for p in (src_dir / "raw").rglob("*") if p.suffix.lower() in (".hwp", ".hwpx"))
    hwp = open_hwp()
    t0 = time.time()
    try:
        for i, f in enumerate(files, 1):
            try:
                st = save_reference(hwp, f, out_dir)
            except Exception as e:  # noqa: BLE001
                st = f"error {type(e).__name__}: {e}"[:200]
            if st != "skip":
                print(f"{i}/{len(files)} {st} {f.name}", flush=True)
    finally:
        hwp.Quit()
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main(*sys.argv[1:4])
