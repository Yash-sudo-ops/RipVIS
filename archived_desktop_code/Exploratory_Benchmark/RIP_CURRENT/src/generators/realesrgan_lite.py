"""
Minimal, dependency-free Real-ESRGAN (RRDBNet, x4plus) inference.

Loads the official RealESRGAN_x4plus.pth weights directly with a hand-written
RRDBNet forward pass instead of the `realesrgan`/`basicsr` packages -- those
pull in `torchvision.transforms.functional_tensor`, which was removed in
torchvision >= 0.17 and breaks basicsr's import at load time on this
environment's torchvision 0.20.1. This file has no dependency beyond torch,
matches the published architecture exactly, and only needs the .pth weight
file (models/RealESRGAN_x4plus.pth).
"""
from pathlib import Path
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

WEIGHTS_PATH = Path(__file__).resolve().parent.parent.parent / "models" / "RealESRGAN_x4plus.pth"


class _ResidualDenseBlock(nn.Module):
    def __init__(self, num_feat: int = 64, num_grow_ch: int = 32) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(num_feat, num_grow_ch, 3, 1, 1)
        self.conv2 = nn.Conv2d(num_feat + num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv3 = nn.Conv2d(num_feat + 2 * num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv4 = nn.Conv2d(num_feat + 3 * num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv5 = nn.Conv2d(num_feat + 4 * num_grow_ch, num_feat, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(negative_slope=0.2, inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x1 = self.lrelu(self.conv1(x))
        x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
        x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
        x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
        x5 = self.conv5(torch.cat((x, x1, x2, x3, x4), 1))
        return x5 * 0.2 + x


class _RRDB(nn.Module):
    def __init__(self, num_feat: int, num_grow_ch: int = 32) -> None:
        super().__init__()
        self.rdb1 = _ResidualDenseBlock(num_feat, num_grow_ch)
        self.rdb2 = _ResidualDenseBlock(num_feat, num_grow_ch)
        self.rdb3 = _ResidualDenseBlock(num_feat, num_grow_ch)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.rdb1(x)
        out = self.rdb2(out)
        out = self.rdb3(out)
        return out * 0.2 + x


class RRDBNet(nn.Module):
    def __init__(self, num_in_ch=3, num_out_ch=3, num_feat=64, num_block=23, num_grow_ch=32) -> None:
        super().__init__()
        self.conv_first = nn.Conv2d(num_in_ch, num_feat, 3, 1, 1)
        self.body = nn.Sequential(*[_RRDB(num_feat, num_grow_ch) for _ in range(num_block)])
        self.conv_body = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_up1 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_up2 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_hr = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_last = nn.Conv2d(num_feat, num_out_ch, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(negative_slope=0.2, inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        feat = self.conv_first(x)
        body_feat = self.conv_body(self.body(feat))
        feat = feat + body_feat
        feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
        feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
        return self.conv_last(self.lrelu(self.conv_hr(feat)))


_model: RRDBNet | None = None
_device: str = "cpu"


def available() -> bool:
    return WEIGHTS_PATH.exists()


def load(device: str = "cuda") -> bool:
    """Load weights once (module-level cache). Returns False if unavailable."""
    global _model, _device
    if _model is not None:
        return True
    if not available():
        return False
    state = torch.load(str(WEIGHTS_PATH), map_location="cpu", weights_only=False)
    state = state.get("params_ema", state.get("params", state))
    net = RRDBNet()
    net.load_state_dict(state, strict=True)
    net.eval()
    _device = device if (device.startswith("cuda") and torch.cuda.is_available()) else "cpu"
    net.to(_device)
    _model = net
    return True


@torch.no_grad()
def upscale_x4(img_bgr: np.ndarray) -> np.ndarray:
    """uint8 BGR HxWx3 -> uint8 BGR (4H)x(4W)x3. Caller must call load() first."""
    if _model is None:
        raise RuntimeError("realesrgan_lite.load() must succeed before upscale_x4()")
    img = img_bgr[:, :, ::-1].astype(np.float32) / 255.0  # BGR -> RGB, [0,1]
    t = torch.from_numpy(img.transpose(2, 0, 1)).unsqueeze(0).to(_device)
    out = _model(t).clamp(0.0, 1.0)
    out = out.squeeze(0).permute(1, 2, 0).cpu().numpy()
    out = (out * 255.0).round().astype(np.uint8)
    return out[:, :, ::-1].copy()  # RGB -> BGR
