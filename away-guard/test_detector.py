import sys, time
from pathlib import Path
from PIL import Image
from detector import PersonDetector, annotate
d = PersonDetector(Path(__file__).parent / "models/yolov8n.onnx")
for p in sys.argv[1:]:
    img = Image.open(p).convert("RGB")
    d.detect(img)  # warm-up
    ts = []
    for _ in range(5):
        t = time.perf_counter(); dets = d.detect(img, conf=0.25); ts.append((time.perf_counter() - t) * 1000)
    print(f"{Path(p).name}: {img.size} persons>=0.25: {[(round(s,2)) for s,_ in dets]}  ms/frame avg={sum(ts)/len(ts):.0f} min={min(ts):.0f}")
    annotate(img, [x for x in dets if x[0] >= 0.45]).save(f"/tmp/ag/annot_{Path(p).stem}.jpg")
