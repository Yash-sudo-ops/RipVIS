"""Reference-calibrated conditioning, scoring and harmonisation for swimmer generation.

Everything here is calibrated against the approved reference render
``sdxl_oct12_reference_exact_replay_20261019/native_inpaint_outputs/candidate_00.jpg``,
measured inside the YOLO person mask against the water ring around it:

    sharp_body 8.94   sharp_body/sharp_water 3.82   chroma_body 9.56

The October 27 anatomy-first run averaged 6.60 ratio_sharp / 19.63 chroma on the same probe:
roughly twice as sharp and twice as saturated as the reference, which is what makes
those swimmers read as a crisp stock photo pasted onto a soft drone frame.

The harmonisation here only ever rescales high-frequency energy and chroma of pixels
the diffusion model generated.  It never copies, warps or blends real person pixels.
"""

from __future__ import annotations

import cv2
import numpy as np

# --- conditioning -----------------------------------------------------------------
# CLIP truncates at 77 tokens and diffusers only warns.  Every prompt below is kept
# under that budget and checked by ``token_report``; the October 27 pipeline silently
# lost the tail of all three of its prompts:
#   GUARD_NEGATIVE  (91 tok) dropped "extra legs, extra hands, extra feet"
#   WATER_NEGATIVE (103 tok) dropped "dry legs, legs above water, entire body above water"
#                            - i.e. the whole submersion instruction of the waterline pass
#   the reference prompt itself (94 tok) dropped "clear skin ... fitted orange life jacket",
#                            which is why the approved render has no life jacket.
# The old negatives also contained "blur, noise", which actively pushed against the soft,
# grainy look of a real drone frame; both are removed here on purpose.
CLIP_LIMIT = 77

SURFACE_TAIL = (
    "photorealistic nadir drone photo; one adult swimmer at the ocean surface; "
    "two separated arms with hands and two separated legs with feet; the waterline "
    "crosses the waist; water in front of the hips and legs; white foam and splash "
    "around the arms; bare skin, plain dark swimwear"
)
# Diving gear was the biggest content drift in the October 27 run (snorkels, masks, fins
# and wetsuits in about half the cases); nothing in the old prompts blocked it.
ANATOMY_NEGATIVE = (
    "snorkel, diving mask, fins, wetsuit, life jacket, surfboard, "
    "two people, duplicate person, extra head, extra arms, extra legs, "
    "missing limbs, fused legs, merged legs, stumps, missing feet, malformed anatomy, "
    "entire body above water, dry legs, "
    "oversaturated, high contrast, sharp cutout, pasted, CGI"
)
WATER_NEGATIVE_SHORT = (
    "snorkel, diving mask, fins, wetsuit, life jacket, "
    "two people, duplicate person, extra limbs, missing limbs, malformed anatomy, "
    "dry legs, legs above water, entire body above water, "
    "oversaturated, high contrast, sharp cutout, pasted, CGI"
)


# --- occlusion pass ------------------------------------------------------------
# Asking the model for "a swimmer whose legs are underwater" makes it redraw the legs
# dry: the swimmer is the subject, so it renders the subject.  To get real occlusion we
# inpaint the OCCLUDER instead - a band of plain ocean water with the person negated -
# and then blend that generated water back over the lower body with a graded alpha.
# Both layers are diffusion output; no real-image pixels are composited.
WATER_ONLY_PROMPT = (
    "ocean water surface seen from directly above; translucent green water, small waves, "
    "ripples, foam streaks and sun glitter; empty open water; photorealistic drone photo"
)
NO_PERSON_NEGATIVE = (
    "person, human, swimmer, body, torso, head, face, arm, hand, leg, foot, skin, "
    "swimwear, boat, surfboard, animal, text"
)


def veil_alpha(band: np.ndarray, body: dict, start_frac: float = 0.38,
               max_veil: float = 0.52, feather: float = 9.0,
               water: np.ndarray | None = None, texture: float = 0.55) -> np.ndarray:
    """Opacity of the generated water over the body: 0 at the waterline, rising to
    ``max_veil`` at the feet, so the lower body is progressively veiled rather than
    erased.  Keeps the head and shoulders completely untouched and fully sharp.

    When ``water`` (the generated water layer, BGR) is supplied the opacity is also
    modulated by that layer's own ripple structure: crests, foam streaks and sun
    glitter occlude more, troughs occlude less.  A flat ramp reads as fog over the
    body; a ramp carrying the water's own texture reads as water crossing it."""
    size = band.shape[0]
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    along = (xx - body["mean"][0]) * body["axis"][0] + (yy - body["mean"][1]) * body["axis"][1]
    length = body["s1"] - body["s0"]
    start = body["s0"] + start_frac * length
    ramp = np.clip((along - start) / max(1e-3, body["s1"] - start), 0.0, 1.0)
    ramp = ramp ** 1.25  # ease in gradually so the legs stay structurally readable
    alpha = (band.astype(np.float32) / 255.0) * ramp * max_veil
    # Feather the geometric ramp first, so smoothing the waterline does not also
    # smooth away the ripple detail added below.
    alpha = cv2.GaussianBlur(alpha, (0, 0), feather)
    if water is not None and texture > 0.0:
        lum = cv2.cvtColor(np.clip(water, 0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY)
        lum = lum.astype(np.float32)
        detail = lum - cv2.GaussianBlur(lum, (0, 0), size * 0.035)
        spread = float(detail.std())
        if spread > 1e-3:
            mod = 1.0 + texture * np.clip(detail / (2.5 * spread), -1.0, 1.0)
            alpha = alpha * mod
    return np.clip(alpha, 0.0, min(0.9, max_veil * (1.0 + texture)))[..., None]


def anatomy_is_coherent(tight: np.ndarray, min_main_fraction: float = 0.88,
                        min_elongation: float = 2.2) -> tuple[bool, dict]:
    """Cheap structural sanity check on the person mask.

    YOLO happily reports 17 keypoints on a malformed body, so keypoint count alone is
    not enough.  Reject masks that break into detached blobs (stray third limbs) or that
    are too round to be a swimming human.

    Elongation is the single best cheap discriminator measured so far: the approved
    reference scores 3.2, renders that read clearly as a swimmer score 3.2-3.6, and the
    ones that read as an indistinct blob score 1.4-1.7.  Hence the 2.2 floor.
    """
    count, labels, stats, _ = cv2.connectedComponentsWithStats((tight > 0).astype(np.uint8), 8)
    if count < 2:
        return False, {"reason": "empty mask"}
    areas = stats[1:, cv2.CC_STAT_AREA]
    main_fraction = float(areas.max() / max(1, areas.sum()))
    ys, xs = np.nonzero(labels == (1 + int(np.argmax(areas))))
    points = np.stack([xs, ys], 1).astype(np.float32)
    eigenvalues = np.linalg.eigvalsh(np.cov((points - points.mean(0)).T))
    elongation = float(np.sqrt(max(eigenvalues) / max(min(eigenvalues), 1e-6)))
    ok = main_fraction >= min_main_fraction and elongation >= min_elongation
    return ok, {"main_fraction": round(main_fraction, 3),
                "elongation": round(elongation, 2), "components": int(count - 1)}


def surface_prompt(pose_text: str) -> str:
    """Pose clause first (CLIP keeps the first 77 tokens), then the reference tail."""
    return f"{pose_text.rstrip('. ')}. {SURFACE_TAIL}"


def token_report(texts: dict, tokenizer) -> dict:
    """Token count per prompt, flagging anything CLIP would silently truncate."""
    report = {}
    for name, text in texts.items():
        count = len(tokenizer(text)["input_ids"])
        report[name] = {"tokens": count, "truncated": count > CLIP_LIMIT}
    return report


# --- measurement ------------------------------------------------------------------
def body_water_rings(tight: np.ndarray, length: float | None = None):
    """Boolean body mask and the water ring just outside it."""
    span = max(9, round(0.12 * (length or max(tight.shape)))) | 1
    near = cv2.dilate(tight, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (span, span))) > 0
    far_span = max(31, round(0.35 * (length or max(tight.shape)))) | 1
    far = cv2.dilate(tight, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (far_span, far_span))) > 0
    return tight > 0, far & ~near


def probe(image: np.ndarray, tight: np.ndarray) -> dict:
    """Micro-contrast and chroma of the swimmer against its surrounding water."""
    body, ring = body_water_rings(tight)
    if not body.any() or not ring.any():
        return {}
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    laplacian = cv2.Laplacian(grey, cv2.CV_32F)
    sharp_body = float(laplacian[body].std())
    sharp_water = float(laplacian[ring].std())
    return {
        "sharp_body": round(sharp_body, 2),
        "sharp_water": round(sharp_water, 2),
        "ratio_sharp": round(sharp_body / max(sharp_water, 1e-3), 2),
        "chroma_body": round(float(np.linalg.norm(lab[..., 1:][body] - 128, axis=1).mean()), 2),
        "dL": round(float(lab[..., 0][body].mean() - lab[..., 0][ring].mean()), 2),
    }


def limb_extremities(tight: np.ndarray, min_branch_frac: float = 0.08) -> int:
    """Number of limb tips: pruned endpoints of the silhouette's morphological skeleton.

    A swimmer seen from above resolves into 5 extremities - head, two arms, two legs.
    This works on pixels, so unlike the pose model it cannot hallucinate a plausible
    skeleton onto malformed ones.  Measured: the approved reference scores 5, renders
    that read correctly score 5, and the two that read as damaged scored 2 and 4.
    Run it on the anatomy pass, before the water veil hides limbs legitimately.
    """
    from skimage.morphology import skeletonize

    binary = (tight > 0).astype(np.uint8)
    if not binary.any():
        return 0
    thin = skeletonize(binary.astype(bool)).astype(np.uint8)
    neighbours = cv2.filter2D(thin, -1, np.array([[1, 1, 1], [1, 10, 1], [1, 1, 1]], np.uint8),
                              borderType=cv2.BORDER_CONSTANT)
    ends = np.argwhere((thin > 0) & (neighbours == 11))
    ys, xs = np.nonzero(binary)
    span = max(xs.max() - xs.min(), ys.max() - ys.min())
    min_length = max(3, int(min_branch_frac * span))
    kept = 0
    for end_y, end_x in ends:
        y, x, previous, steps = int(end_y), int(end_x), None, 0
        while steps < min_length:
            around = [(y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                      if (dy or dx) and 0 <= y + dy < thin.shape[0] and 0 <= x + dx < thin.shape[1]
                      and thin[y + dy, x + dx]]
            forward = [point for point in around if point != previous]
            if len(forward) != 1:
                break
            previous, (y, x) = (y, x), forward[0]
            steps += 1
        kept += steps >= min_length
    return kept


# COCO-17 skeleton: a malformed limb keeps its keypoint count but breaks its proportions.
L_ARM, R_ARM = ((5, 7), (7, 9)), ((6, 8), (8, 10))
L_LEG, R_LEG = ((11, 13), (13, 15)), ((12, 14), (14, 16))


def skeleton_is_plausible(xy: np.ndarray, conf: np.ndarray, min_conf: float = 0.3,
                          max_segment_ratio: float = 2.6,
                          max_side_ratio: float = 2.4) -> tuple[bool, dict]:
    """Check limb proportions, not keypoint count.

    YOLO reported 16-17 keypoints on bodies with a forked leg or a stub arm, so counting
    them cannot catch limb-level damage.  Real limbs have an upper and lower segment of
    comparable length, and left and right limbs of comparable total length; a malformed
    or fused limb violates one of those badly.  Limbs whose keypoints are low confidence
    (legitimately hidden under water) are skipped rather than failed.
    """
    def length(a, b):
        if conf[a] < min_conf or conf[b] < min_conf:
            return None
        return float(np.linalg.norm(xy[a] - xy[b]))

    detail, ok = {}, True
    for name, limb in (("l_arm", L_ARM), ("r_arm", R_ARM),
                       ("l_leg", L_LEG), ("r_leg", R_LEG)):
        upper, lower = length(*limb[0]), length(*limb[1])
        if upper is None or lower is None or min(upper, lower) < 1e-3:
            continue
        ratio = max(upper, lower) / min(upper, lower)
        detail[name] = round(ratio, 2)
        if ratio > max_segment_ratio:
            ok = False
    for side_a, side_b, label in (("l_arm", "r_arm", "arms"), ("l_leg", "r_leg", "legs")):
        if side_a in detail and side_b in detail:
            pair = [detail[side_a], detail[side_b]]
            spread = max(pair) / max(min(pair), 1e-3)
            detail[label] = round(spread, 2)
            if spread > max_side_ratio:
                ok = False
    return ok, detail


def split_body(tight: np.ndarray, body: dict, frac: float = 0.45):
    """Upper (head/torso/arms) and lower (hips/legs) halves along the body axis."""
    size = tight.shape[0]
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    along = (xx - body["mean"][0]) * body["axis"][0] + (yy - body["mean"][1]) * body["axis"][1]
    length = body["s1"] - body["s0"]
    inside = tight > 0
    return (inside & (along < body["s0"] + frac * length),
            inside & (along > body["s1"] - frac * length))


def region_sharpness(image: np.ndarray, region: np.ndarray) -> float:
    if not region.any():
        return 0.0
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return float(cv2.Laplacian(grey, cv2.CV_32F)[region].std())


def lower_visibility(image: np.ndarray, tight: np.ndarray, body: dict) -> float:
    """Mean CIELAB distance of the lower body from the water around the swimmer."""
    _, ring = body_water_rings(tight, body["s1"] - body["s0"])
    _, lower = split_body(tight, body)
    if not ring.any() or not lower.any():
        return float("nan")
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    water = np.median(lab[ring], axis=0)
    return float(np.linalg.norm(lab[lower] - water, axis=1).mean())


def veil_reduction(before: np.ndarray, after: np.ndarray, tight: np.ndarray,
                   body: dict) -> float:
    """Fraction of the lower body's contrast against the water that the veil removed.

    This is a *relative* measure on the same image, so unlike ``submersion_ratio`` it is
    not confounded by skin or water colour (pale legs on dark green water score as
    "visible" even when genuinely underwater, which is why the approved reference reads
    1.04 on the absolute ratio despite clearly having submerged legs).
    """
    start, end = lower_visibility(before, tight, body), lower_visibility(after, tight, body)
    if start != start or end != end or start <= 0:
        return float("nan")
    return float(1.0 - end / start)


def submersion_ratio(image: np.ndarray, tight: np.ndarray, body: dict) -> float:
    """visibility(lower 35% of the body) / visibility(upper 35%).

    1.0 means the legs stand out from the water as strongly as the head and shoulders;
    lower means the lower body is veiled by water.  Used to pick the most submerged
    waterline attempt that still passes the anatomy floor.
    """
    _, ring = body_water_rings(tight, body["s1"] - body["s0"])
    inside = tight > 0
    if not inside.any() or not ring.any():
        return float("nan")
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    size = tight.shape[0]
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    along = (xx - body["mean"][0]) * body["axis"][0] + (yy - body["mean"][1]) * body["axis"][1]
    length = body["s1"] - body["s0"]
    water = np.median(lab[ring], axis=0)
    upper = inside & (along < body["s0"] + 0.35 * length)
    lower = inside & (along > body["s0"] + 0.65 * length)
    if not upper.any() or not lower.any():
        return float("nan")
    vis = lambda m: float(np.linalg.norm(lab[m] - water, axis=1).mean())
    top = vis(upper)
    return vis(lower) / top if top else float("nan")


# Reference values, measured by ``probe`` above on the approved render
#   generated_images/sdxl_oct12_reference_exact_replay_20261019/native_inpaint_outputs/candidate_00.jpg
# inside its YOLO person mask.  These MUST be measured with this same ``probe``: an earlier
# calibration used a fixed-kernel water ring and read 2.17, which over-blurred every swimmer.
# Re-measure with ``python -c "import swimmer_realism, ..."`` if ``body_water_rings`` changes.
REFERENCE = {"ratio_sharp": 3.82, "chroma_body": 9.56}


def realism_penalty(stats: dict, sharp_weight: float = 2.0, chroma_weight: float = 0.35) -> float:
    """Cost of being sharper or more saturated than the approved reference.

    Only excess is penalised: a swimmer softer or more muted than the reference is
    never pushed back up, because the frames themselves vary in sharpness.
    """
    if not stats:
        return 0.0
    sharp_excess = max(0.0, stats["ratio_sharp"] - REFERENCE["ratio_sharp"])
    chroma_excess = max(0.0, stats["chroma_body"] - REFERENCE["chroma_body"])
    return sharp_weight * sharp_excess + chroma_weight * chroma_excess


# --- harmonisation ----------------------------------------------------------------
def _feather(tight: np.ndarray, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(tight.astype(np.float32) / 255.0, (0, 0), max(1.0, sigma))[..., None]


def harmonise(image: np.ndarray, tight: np.ndarray,
              ratio_target: float = REFERENCE["ratio_sharp"],
              chroma_target: float = REFERENCE["chroma_body"],
              max_sigma: float = 3.0, blur: bool = False,
              chroma_floor: float = 0.75) -> tuple[np.ndarray, dict]:
    """Gently grade the generated swimmer toward the reference look.

    ``blur`` is OFF by default and should stay off: blurring to hit the sharpness
    target destroys the anatomy (it turned a swimmer into an unidentifiable pale blob
    in testing).  Sharpness is handled by *selecting* a better candidate instead - see
    ``realism_penalty`` - never by degrading pixels.  Chroma is only pulled down when
    it clearly overshoots, and never below ``chroma_floor`` of its original value.
    """
    before = probe(image, tight)
    if not before:
        return image, {"applied": False, "reason": "no mask"}
    result = image.astype(np.float32)
    alpha = _feather(tight, max(2.0, 0.02 * max(tight.shape)))
    applied = {}

    # 1. micro-contrast: search the smallest blur that reaches the target ratio.
    if blur and before["ratio_sharp"] > ratio_target:
        best = None
        for sigma in np.arange(0.4, max_sigma + 0.01, 0.2):
            blurred = cv2.GaussianBlur(result, (0, 0), float(sigma))
            trial = (blurred * alpha + result * (1 - alpha)).astype(np.uint8)
            ratio = probe(trial, tight).get("ratio_sharp", 1e9)
            best = (float(sigma), trial, ratio)
            if ratio <= ratio_target:
                break
        if best is not None:
            result = best[1].astype(np.float32)
            applied["blur_sigma"] = round(best[0], 2)

    # 2. chroma: pull a/b toward neutral inside the body only.
    current = probe(result.astype(np.uint8), tight)
    if current.get("chroma_body", 0) > chroma_target:
        scale = float(np.clip(chroma_target / current["chroma_body"], chroma_floor, 1.0))
        lab = cv2.cvtColor(result.astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
        lab[..., 1:] = 128 + (lab[..., 1:] - 128) * (scale * alpha + (1 - alpha))
        result = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
        applied["chroma_scale"] = round(scale, 3)

    # 3. give back the grain the blur removed, at the water's own noise level.
    if "blur_sigma" in applied:
        grain_sigma = max(0.0, probe(result.astype(np.uint8), tight).get("sharp_water", 0) * 0.35)
        if grain_sigma > 0:
            rng = np.random.default_rng(0xC0FFEE)
            noise = rng.normal(0, grain_sigma, result.shape[:2]).astype(np.float32)[..., None]
            result = result + noise * alpha
        applied["grain_sigma"] = round(grain_sigma, 2)

    out = np.clip(result, 0, 255).astype(np.uint8)
    return out, {"applied": bool(applied), **applied,
                 "before": before, "after": probe(out, tight)}
