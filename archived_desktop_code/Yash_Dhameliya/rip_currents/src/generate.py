"""Test time: paint swimmers into RipVIS frames with the fine-tuned adapter."""

from pathlib import Path

import json

import cv2
import numpy as np
import torch
from PIL import Image
from safetensors import safe_open

from config import Config
from data import Sample, list_frames, load_samples, sample_silhouette, split_samples, swimmer_reference
from masks import canonical_swimmer_mask, ellipse_mask, interaction_mask
from model import expand_powerpaint_task_tokens, load_pipeline
from placement import find_water_spot
from preview import make_preview
from runs import Run


def load_generator(cfg: Config, lora_dir: Path | None):
    pipe = load_pipeline(cfg, torch.float16)
    if cfg.use_lora and lora_dir is not None:
        pipe.load_lora_weights(str(lora_dir), adapter_name="swimmer")
        pipe.set_adapters(["swimmer"], [cfg.lora_scale])
        with safe_open(str(lora_dir / "pytorch_lora_weights.safetensors"), "pt") as f:
            expected = sum("lora_A" in k for k in f.keys())
        loaded = sum(hasattr(m, "lora_A") and "swimmer" in m.lora_A for m in pipe.unet.modules())
        if loaded != expected:            # a partly loaded adapter would not be the model that was trained
            raise RuntimeError(f"adapter only partly loaded: {loaded} of {expected} LoRA modules")
    if cfg.use_ip_adapter:
        pipe.load_ip_adapter("h94/IP-Adapter", subfolder="sdxl_models",
                             weight_name="ip-adapter_sdxl.safetensors")
        pipe.set_ip_adapter_scale(cfg.ip_adapter_scale)
    if cfg.cpu_offload:
        pipe.enable_model_cpu_offload()
    else:
        pipe.to("cuda")
    pipe.vae.enable_slicing()
    return pipe


def patch_tint(before: np.ndarray, painted: np.ndarray, mask: np.ndarray, rim: int) -> float:
    """Colour gap (CIELAB distance) between the generated water just inside the mask edge and the
    real water just outside it. Near 0-5 is invisible; above ~10 the patch shows as a tinted disc."""
    inside = (mask > 0) & ~(cv2.erode(mask, np.ones((rim, rim), np.uint8)) > 0)
    outside = (cv2.dilate(mask, np.ones((rim, rim), np.uint8)) > 0) & ~(mask > 0)
    if not inside.any() or not outside.any():
        return 0.0
    lab = lambda img: cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32) * [100 / 255, 1, 1] - [0, 128, 128]
    return float(np.linalg.norm(np.median(lab(painted)[inside], axis=0) - np.median(lab(before)[outside], axis=0)))


def harmonize_and_submerge(before: np.ndarray, painted: np.ndarray, mask: np.ndarray,
                           veil_strength: float, core_veil: float = 0.0) -> np.ndarray:
    """Match colour at the generated boundary and let water cover thin/edge body regions.

    Only background-water pixels are mixed in; all person appearance still comes from diffusion.
    The mask centre remains untouched so the head/torso stay identifiable.
    """
    binary = (mask > 0).astype(np.uint8)
    if not binary.any():
        return painted
    rim_px = max(3, round(0.025 * max(mask.shape)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rim_px + 1,) * 2)
    inner_rim = (binary > 0) & ~(cv2.erode(binary, kernel) > 0)
    outer_rim = (cv2.dilate(binary, kernel) > 0) & ~(binary > 0)

    result = painted.copy()
    if inner_rim.any() and outer_rim.any():
        src = cv2.cvtColor(before, cv2.COLOR_BGR2LAB).astype(np.float32)
        dst = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
        shift = np.median(src[outer_rim], axis=0) - np.median(dst[inner_rim], axis=0)
        shift = np.clip(shift, (-18, -12, -12), (18, 12, 12))
        dist = cv2.distanceTransform(binary, cv2.DIST_L2, 3)
        edge_weight = np.clip(1.0 - dist / max(1.0, 3 * rim_px), 0, 1)[..., None]
        corrected = dst + edge_weight * shift
        result = cv2.cvtColor(np.clip(corrected, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)

    if veil_strength > 0 or core_veil > 0:
        dist = cv2.distanceTransform(binary, cv2.DIST_L2, 3)
        edge = np.clip(1.0 - dist / max(1.0, 0.22 * dist.max()), 0, 1)
        # Keep the anatomy clear: only half of the requested core veil is global. A narrow,
        # deterministic ripple band carries the remaining water texture across part of the body.
        yy, xx = np.mgrid[:binary.shape[0], :binary.shape[1]]
        band_width = max(4.0, binary.shape[1] * 0.018)
        ripple_axis = yy - binary.shape[0] * 0.52 - np.sin(xx / 17.0) * band_width
        ripple = np.exp(-0.5 * (ripple_axis / band_width) ** 2)
        veil = ((0.45 * core_veil + veil_strength * edge + 0.65 * core_veil * ripple) * binary)[..., None]
        veil = np.clip(veil, 0, 0.45)
        water = cv2.GaussianBlur(before, (0, 0), 0.7)
        result = (result * (1 - veil) + water * veil).astype(np.uint8)
    return result


def pose_submersion_opacity(mask: np.ndarray, joints: np.ndarray) -> np.ndarray:
    """Return anatomy-aware original-water opacity in ``[0, 1]``.

    Head, upper back and the recovery arm stay close to the surface.  The other
    arm crosses the waterline, while hips and both complete legs are underwater.
    """
    binary = (mask > 0).astype(np.uint8)
    if not binary.any():
        return np.zeros(mask.shape, np.float32)

    head = joints[0].astype(np.float32)
    shoulders = ((joints[2] + joints[5]) * 0.5).astype(np.float32)
    hips = ((joints[8] + joints[11]) * 0.5).astype(np.float32)
    ankles = ((joints[10] + joints[13]) * 0.5).astype(np.float32)
    axis = ankles - head
    axis_norm = float(np.dot(axis, axis))
    if axis_norm < 1.0:
        return np.zeros(mask.shape, np.float32)

    yy, xx = np.mgrid[:mask.shape[0], :mask.shape[1]].astype(np.float32)
    along = ((xx - head[0]) * axis[0] + (yy - head[1]) * axis[1]) / axis_norm
    shoulder_t = float(np.dot(shoulders - head, axis) / axis_norm)
    hip_t = float(np.dot(hips - head, axis) / axis_norm)
    # Smooth optical-depth ramp: face/head stay identifiable, torso crosses the
    # surface, and both legs are clearly visible beneath translucent water.
    torso_ramp = np.clip((along - shoulder_t) / max(0.05, hip_t - shoulder_t), 0, 1)
    leg_ramp = np.clip((along - hip_t) / max(0.05, 1.0 - hip_t), 0, 1)
    # Preserve enough local contrast to read the submerged anatomy at drone
    # scale.  Previous values covered legs with up to 84% textured water and
    # made a valid body look noisy or absent.
    opacity = 0.06 + 0.18 * torso_ramp + 0.28 * leg_ramp

    limb_width = max(3, round(np.linalg.norm(joints[2] - joints[5]) * 0.42))
    recovery = np.zeros(mask.shape, np.uint8)
    submerged_arm = np.zeros(mask.shape, np.uint8)
    for canvas, chain in ((recovery, (2, 3, 4)), (submerged_arm, (5, 6, 7))):
        for a, b in zip(chain[:-1], chain[1:]):
            cv2.line(canvas, tuple(np.rint(joints[a]).astype(int)),
                     tuple(np.rint(joints[b]).astype(int)), 255, limb_width, cv2.LINE_AA)
    opacity[recovery > 0] = np.minimum(opacity[recovery > 0], 0.16)
    opacity[submerged_arm > 0] = np.maximum(opacity[submerged_arm > 0], 0.36)
    head_radius = max(3, round(np.linalg.norm(joints[2] - joints[5]) * 0.30))
    head_mask = np.zeros(mask.shape, np.uint8)
    cv2.circle(head_mask, tuple(np.rint(joints[0]).astype(int)), head_radius, 255, -1)
    opacity[head_mask > 0] = np.minimum(opacity[head_mask > 0], 0.07)

    # Two irregular wave crests crossing the body make the water/body ordering
    # unambiguous.  They follow the body axis rather than image rows.
    cross = ((xx - head[0]) * -axis[1] + (yy - head[1]) * axis[0]) / np.sqrt(axis_norm)
    wave = np.sin(cross / 8.0) * 0.018
    crest = np.exp(-0.5 * ((along - (hip_t - 0.06 + wave)) / 0.025) ** 2)
    crest += 0.65 * np.exp(-0.5 * ((along - (hip_t + 0.22 - wave)) / 0.022) ** 2)
    opacity = np.clip(opacity + 0.09 * crest, 0.04, 0.66) * binary
    return opacity.astype(np.float32)


def pose_aware_submerge(before: np.ndarray, painted: np.ndarray, mask: np.ndarray,
                        joints: np.ndarray) -> np.ndarray:
    """Composite refracted original water over a person using anatomical depth."""
    binary = (mask > 0).astype(np.uint8)
    if not binary.any():
        return painted
    opacity = pose_submersion_opacity(mask, joints)
    head = joints[0].astype(np.float32)
    hips = ((joints[8] + joints[11]) * 0.5).astype(np.float32)
    ankles = ((joints[10] + joints[13]) * 0.5).astype(np.float32)
    axis = ankles - head
    axis_norm = float(np.dot(axis, axis))
    yy, xx = np.mgrid[:mask.shape[0], :mask.shape[1]].astype(np.float32)
    along = ((xx - head[0]) * axis[0] + (yy - head[1]) * axis[1]) / max(axis_norm, 1.0)
    hip_t = float(np.dot(hips - head, axis) / max(axis_norm, 1.0))

    # Refract the *real* background water by a few pixels.  This keeps its local
    # colour/lighting and prevents the dry decal appearance.
    amp = max(1.0, mask.shape[1] * 0.006)
    map_x = xx + amp * np.sin(yy / 13.0 + along * 7.0)
    map_y = yy + 0.65 * amp * np.sin(xx / 17.0 - along * 5.0)
    water = cv2.remap(before, map_x, map_y, cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_REFLECT_101)
    water = cv2.GaussianBlur(water, (0, 0), 1.35)

    alpha = opacity[..., None]
    result = painted.astype(np.float32) * (1 - alpha) + water.astype(np.float32) * alpha
    # A subtle underwater cyan absorption cue, restricted to hips-to-ankles.
    underwater = (np.clip((along - hip_t) / max(0.05, 1.0 - hip_t), 0, 1) * binary)[..., None]
    tint = np.zeros_like(result)
    tint[..., 0], tint[..., 1], tint[..., 2] = 10, 5, -9  # BGR: lose red, gain blue/green
    result += underwater * tint
    return np.clip(result, 0, 255).astype(np.uint8)


def clean_subject_texture(painted: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Suppress isolated diffusion speckle while retaining anatomical edges and water outside."""
    binary = (mask > 0).astype(np.uint8)
    if not binary.any():
        return painted
    smooth = cv2.bilateralFilter(painted, 5, 18, 18)
    core = cv2.erode(binary, np.ones((3, 3), np.uint8)).astype(np.float32)[..., None]
    return np.clip(painted * (1 - 0.52 * core) + smooth * (0.52 * core), 0, 255).astype(np.uint8)


def paint_swimmer_candidates(pipe, frame: np.ndarray, center: tuple[int, int],
                             size_wh: tuple[int, int], cfg: Config, seed: int,
                             shape_mask: np.ndarray | None = None,
                             reference_image: Image.Image | None = None,
                             candidate_count: int | None = None):
    """Generate every candidate without automatically discarding low-contrast swimmers.

    Returns tuples of (composited frame, swimmer bbox, boundary tint, seed). The organic subject
    mask drives anatomy/submersion; a wider interaction mask gives diffusion room for water physics.
    """
    H, W = frame.shape[:2]
    (cx, cy), (w, h), size = center, size_wh, cfg.image_size
    side = min(round(max(w, h) / cfg.occupancy), H, W)
    x0 = int(np.clip(cx - side // 2, 0, W - side))
    y0 = int(np.clip(cy - side // 2, 0, H - side))
    window = frame[y0:y0 + side, x0:x0 + side]

    k = size / side
    patch = cv2.resize(window, (size, size), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    if shape_mask is None:
        if cfg.canonical_test_pose:
            subject_mask = canonical_swimmer_mask(size, ((cx - x0) * k, (cy - y0) * k),
                                                  w * k, h * k, cfg.mask_pad)
        else:
            subject_mask = ellipse_mask(size, ((cx - x0) * k, (cy - y0) * k),
                                        w * k, h * k, cfg.mask_pad)
    else:
        fitted = cv2.resize(shape_mask, (max(1, w), max(1, h)), interpolation=cv2.INTER_NEAREST)
        local = np.zeros((side, side), np.uint8)
        lx, ly = round(cx - x0 - w / 2), round(cy - y0 - h / 2)
        xa, ya, xb, yb = max(0, lx), max(0, ly), min(side, lx + w), min(side, ly + h)
        if xb > xa and yb > ya:
            local[ya:yb, xa:xb] = fitted[ya - ly:yb - ly, xa - lx:xb - lx]
        subject_mask = cv2.resize(local, (size, size), interpolation=cv2.INTER_NEAREST)
    diffusion_mask = interaction_mask(subject_mask, cfg.interaction_pad)

    conditioning = {"ip_adapter_image": reference_image} if cfg.use_ip_adapter and reference_image is not None else {}
    candidates = []
    for attempt in range(max(1, candidate_count if candidate_count is not None else cfg.anatomy_candidates)):
        candidate_seed = seed + attempt * 10007
        result = pipe(
            prompt=expand_powerpaint_task_tokens(cfg.prompt),
            negative_prompt=expand_powerpaint_task_tokens(cfg.negative_prompt),
            image=Image.fromarray(cv2.cvtColor(patch, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(diffusion_mask),
            height=size, width=size, strength=cfg.strength, guidance_scale=cfg.guidance,
            num_inference_steps=cfg.infer_steps,
            generator=torch.Generator("cpu").manual_seed(candidate_seed), **conditioning,
        ).images[0]
        # Preserve the generated interaction ring, but clean and submerge only the body itself.
        painted = cv2.resize(cv2.cvtColor(np.array(result), cv2.COLOR_RGB2BGR),
                             (side, side), interpolation=cv2.INTER_AREA)
        subject_side = cv2.resize(subject_mask, (side, side), interpolation=cv2.INTER_NEAREST)
        interaction_side = cv2.resize(diffusion_mask, (side, side), interpolation=cv2.INTER_NEAREST)
        painted = clean_subject_texture(painted, subject_side)
        painted = harmonize_and_submerge(window, painted, subject_side, cfg.submersion_veil,
                                         cfg.core_submersion_veil)
        tint = patch_tint(window, painted, interaction_side,
                          rim=max(3, round(0.08 * max(w, h))) | 1)
        alpha = interaction_side.astype(np.float32) / 255
        ksize = max(3, round(cfg.feather * max(w, h)) | 1)
        alpha = cv2.GaussianBlur(alpha, (ksize, ksize), 0)[..., None]
        out = frame.copy()
        out[y0:y0 + side, x0:x0 + side] = (alpha * painted + (1 - alpha) * window).astype(np.uint8)
        bbox = (max(0, cx - w // 2), max(0, cy - h // 2),
                min(W, cx + w // 2), min(H, cy + h // 2))
        candidates.append((out, bbox, tint, candidate_seed))
    return candidates


def paint_swimmer(pipe, frame: np.ndarray, center: tuple[int, int], size_wh: tuple[int, int],
                  cfg: Config, seed: int, shape_mask: np.ndarray | None = None,
                  reference_image: Image.Image | None = None):
    """Compatibility wrapper for reference evaluation: return one candidate only."""
    result, bbox, tint, candidate_seed = paint_swimmer_candidates(
        pipe, frame, center, size_wh, cfg, seed, shape_mask, reference_image, candidate_count=1)[0]
    return result, bbox, tint, candidate_seed


def candidate_contact_sheet(candidates, bbox: tuple[int, int, int, int]) -> np.ndarray:
    """Side-by-side zooms so a human can compare every seed without an automatic gatekeeper."""
    tiles = []
    for index, (frame, candidate_bbox, tint, seed) in enumerate(candidates):
        x1, y1, x2, y2 = candidate_bbox
        height, width = frame.shape[:2]
        side = min(max(64, round(max(x2 - x1, y2 - y1) * 3)), height, width)
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        xa = int(np.clip(cx - side // 2, 0, width - side))
        ya = int(np.clip(cy - side // 2, 0, height - side))
        tile = cv2.resize(frame[ya:ya + side, xa:xa + side], (384, 384), interpolation=cv2.INTER_CUBIC)
        cv2.putText(tile, f"candidate {index} | seed {seed} | tint {tint:.1f}", (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.56, (0, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    return np.hstack(tiles)


def write_yolo_label(path: Path, bbox: tuple[int, int, int, int], W: int, H: int) -> None:
    x1, y1, x2, y2 = bbox
    path.write_text(f"0 {(x1 + x2) / 2 / W:.6f} {(y1 + y2) / 2 / H:.6f} {(x2 - x1) / W:.6f} {(y2 - y1) / H:.6f}\n")


def run_reference(cfg: Config, run: Run, pipe, lora_dir: Path | None) -> None:
    """Repaint held-out people (never seen in training) at their own location and posture and
    save real | generated side by side. The mask hides the real swimmer; only its box shape is used."""
    split_file = lora_dir.parent / "split.json" if lora_dir is not None else None
    if cfg.reference_samples <= 0 or split_file is None or not split_file.exists():
        run.log("[reference] skipped (no split.json next to the adapter, or reference_samples=0)")
        return
    if cfg.reference_source not in ("train", "val"):
        raise ValueError("reference_source must be 'train' or 'val'")
    held_out = json.loads(split_file.read_text())[cfg.reference_source]
    by_name = {s.image.name: s for s in load_samples(cfg.dataset_dir)}
    picks = held_out[::max(1, len(held_out) // cfg.reference_samples)][:cfg.reference_samples]
    out = run.subdir("test") / "reference"
    out.mkdir(exist_ok=True)

    tints = []
    for i, name in enumerate(picks):
        sample = by_name[name]
        frame = cv2.imread(str(sample.image))
        x1, y1, x2, y2 = sample.bbox
        shape = sample_silhouette(sample, cfg, frame)
        result, _, tint, candidate_seed = paint_swimmer(
            pipe, frame, ((x1 + x2) // 2, (y1 + y2) // 2), (x2 - x1, y2 - y1),
            cfg, seed=cfg.seed + 1000 + i, shape_mask=shape,
            reference_image=swimmer_reference(sample))
        tints.append(tint)
        H, W = frame.shape[:2]
        side = min(int(max(x2 - x1, y2 - y1) * 3), H, W)
        cx0 = int(np.clip((x1 + x2) // 2 - side // 2, 0, W - side))
        cy0 = int(np.clip((y1 + y2) // 2 - side // 2, 0, H - side))
        pair = []
        for label, img in (("real", frame), (f"generated (seed {candidate_seed}, tint {tint:.1f})", result)):
            tile = cv2.resize(img[cy0:cy0 + side, cx0:cx0 + side], (512, 512), interpolation=cv2.INTER_CUBIC)
            cv2.putText(tile, label, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2, cv2.LINE_AA)
            pair.append(tile)
        cv2.imwrite(str(out / f"ref_{i:04d}_{Path(name).stem}.jpg"), np.hstack(pair))
    run.log(f"[reference] {len(picks)} held-out people: real vs generated in {out} | "
            f"mean patch tint {np.mean(tints):.1f} (max {np.max(tints):.1f})")


def run_test(cfg: Config, run: Run, lora_dir: Path | None) -> Path:
    """Generate and save every candidate on test frames, plus human-review contact sheets."""
    out = run.subdir("test")
    images, labels, previews, sheets = (out / n for n in ("images", "labels", "previews", "contact_sheets"))
    for d in (images, labels, previews, sheets):
        d.mkdir()

    frames = list_frames(cfg.test_frames_dir)
    if not frames:
        raise FileNotFoundError(f"no test frames in {cfg.test_frames_dir}")
    # Swimmer sizes/shapes are drawn from the training set so test matches what the adapter saw.
    all_samples = load_samples(cfg.dataset_dir)
    filtered_train, filtered_val = split_samples(all_samples, cfg)
    shape_samples = filtered_train + filtered_val
    run.log(f"[test] {cfg.num_samples} placements x {max(1, cfg.anatomy_candidates)} saved candidates "
            f"using {len(shape_samples)} filtered organic masks on {len(frames)} frames | adapter: "
            f"{lora_dir if cfg.use_lora else 'none (base model)'}")

    trained_cfg = lora_dir.parent / "config.json" if (cfg.use_lora and lora_dir is not None) else None
    if trained_cfg is not None and trained_cfg.exists():
        trained = json.loads(trained_cfg.read_text())
        diff = {k: (trained.get(k), getattr(cfg, k)) for k in ("prompt", "image_size", "occupancy", "mask_pad")
                if trained.get(k) != getattr(cfg, k)}
        if diff:
            run.log(f"[test] WARNING settings differ from the training run (trained, now): {diff}")

    pipe = load_generator(cfg, lora_dir)
    rng = np.random.default_rng(cfg.seed)
    manifest = []
    for i in range(cfg.num_samples):
        frame_path = frames[i % len(frames)]
        frame = cv2.imread(str(frame_path))
        shape_sample = shape_samples[int(rng.integers(len(shape_samples)))]
        x1, y1, x2, y2 = shape_sample.bbox
        if cfg.canonical_test_pose:
            length = round(max(x2 - x1, y2 - y1) * cfg.test_scale * cfg.canonical_scale)
            size_wh = (length, max(24, round(length / cfg.canonical_aspect)))
        else:
            size_wh = (round((x2 - x1) * cfg.test_scale), round((y2 - y1) * cfg.test_scale))
        spot = find_water_spot(frame, max(size_wh), rng, cfg.edge_margin)
        if spot is None:
            run.log(f"[test {i:04d}] no calm-water spot on {frame_path.name}, skipped")
            continue

        name = f"sample_{i:04d}"
        shape = None if cfg.canonical_test_pose else sample_silhouette(shape_sample, cfg)
        candidates = paint_swimmer_candidates(
            pipe, frame, spot, size_wh, cfg, seed=cfg.seed + i,
            shape_mask=shape, reference_image=swimmer_reference(shape_sample))
        bbox = candidates[0][1]
        cv2.imwrite(str(sheets / f"{name}.jpg"), candidate_contact_sheet(candidates, bbox),
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        for candidate_index, (result, bbox, tint, candidate_seed) in enumerate(candidates):
            candidate_name = f"{name}_candidate_{candidate_index:02d}"
            H, W = result.shape[:2]
            cv2.imwrite(str(images / f"{candidate_name}.jpg"), result, [cv2.IMWRITE_JPEG_QUALITY, 95])
            write_yolo_label(labels / f"{candidate_name}.txt", bbox, W, H)
            cv2.imwrite(str(previews / f"{candidate_name}.jpg"), make_preview(
                result, bbox, f"#{i:04d} candidate {candidate_index} | seed {candidate_seed} | "
                f"H={bbox[3] - bbox[1]}px | tint={tint:.1f}"))
            manifest.append({"sample": name, "candidate": candidate_index,
                             "frame": frame_path.name, "center": list(spot),
                             "size_wh": list(size_wh), "bbox": list(bbox), "seed": candidate_seed,
                             "shape_source": shape_sample.image.name,
                             "patch_tint": round(tint, 2)})
            run.log(f"[test {i:04d} candidate {candidate_index:02d}] {candidate_name} on "
                    f"{frame_path.name} at {spot} | seed {candidate_seed} | patch tint {tint:.1f}")

    run.save_json("test/manifest.json", {"adapter": str(lora_dir) if cfg.use_lora else None, "samples": manifest})
    if manifest:
        run.log(f"[test] saved all {len(manifest)} generated candidates in {out} | "
                f"mean patch tint {np.mean([m['patch_tint'] for m in manifest]):.1f}")
    run_reference(cfg, run, pipe, lora_dir if cfg.use_lora else None)
    return out
