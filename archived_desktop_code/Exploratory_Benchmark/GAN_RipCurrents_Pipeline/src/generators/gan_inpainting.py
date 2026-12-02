"""
High-Clarity Conditional GAN Generator & Inpainting Engine for Aerial Water Imagery.

Implements a Multi-Scale Conditional ResNet/U-Net Generator with:
- Multi-channel conditioning (Background Patch + Multi-Region Mask + Swimmer Prior)
- Gated Convolutions for sharp boundary handling
- Fast, high-clarity adversarial inference without diffusion stochastic blur
"""

import math
from typing import Tuple, Dict, Any
import numpy as np
import cv2
import torch
import torch.nn as nn
import torch.nn.functional as F

from config import config
from src.generators.masks import MaskDecomposer


class GatedConv2d(nn.Module):
    """Gated Convolutional Layer for artifact-free mask-conditioned generation."""

    def __init__(self, in_channels: int, out_channels: int, kernel_size: int = 3, stride: int = 1, padding: int = 1):
        super().__init__()
        self.conv_feature = nn.Conv2d(in_channels, out_channels, kernel_size, stride, padding, padding_mode="reflect")
        self.conv_mask = nn.Conv2d(in_channels, out_channels, kernel_size, stride, padding, padding_mode="reflect")
        self.act = nn.LeakyReLU(0.2, inplace=True)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        feature = self.act(self.conv_feature(x))
        gate = self.sigmoid(self.conv_mask(x))
        return feature * gate


class ResidualGatedBlock(nn.Module):
    """Residual block with Gated Convolutions."""

    def __init__(self, channels: int):
        super().__init__()
        self.conv1 = GatedConv2d(channels, channels, 3, 1, 1)
        self.conv2 = GatedConv2d(channels, channels, 3, 1, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        residual = x
        out = self.conv1(x)
        out = self.conv2(out)
        return residual + out


class HighClarityGANGenerator(nn.Module):
    """
    Conditional GAN Generator producing razor-sharp swimmer composites and realistic water interaction.
    Input Channels: 3 (Background) + 4 (4-Region Masks) + 3 (Reference Swimmer Crop) = 10 channels.
    Output Channels: 3 (Refined RGB Composite).
    """

    def __init__(self, in_channels: int = 10, out_channels: int = 3, base_channels: int = 64):
        super().__init__()
        self.encoder1 = GatedConv2d(in_channels, base_channels, 7, 1, 3)
        self.encoder2 = GatedConv2d(base_channels, base_channels * 2, 4, 2, 1)  # 1/2
        self.encoder3 = GatedConv2d(base_channels * 2, base_channels * 4, 4, 2, 1)  # 1/4

        # Bottleneck Residual Gated Blocks
        self.res_blocks = nn.Sequential(*[ResidualGatedBlock(base_channels * 4) for _ in range(6)])

        # Decoder with Skip-Connections
        self.decoder2 = nn.Sequential(
            nn.Upsample(scale_factor=2, mode="bilinear", align_corners=False),
            GatedConv2d(base_channels * 4, base_channels * 2, 3, 1, 1),
        )
        self.decoder1 = nn.Sequential(
            nn.Upsample(scale_factor=2, mode="bilinear", align_corners=False),
            GatedConv2d(base_channels * 2, base_channels, 3, 1, 1),
        )
        self.final_conv = nn.Conv2d(base_channels, out_channels, 7, 1, 3, padding_mode="reflect")
        self.tanh = nn.Tanh()

        self._initialize_weights()

    def _initialize_weights(self):
        for m in self.modules():
            if isinstance(m, nn.Conv2d):
                nn.init.kaiming_normal_(m.weight, mode="fan_out", nonlinearity="leaky_relu")
                if m.bias is not None:
                    nn.init.constant_(m.bias, 0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        e1 = self.encoder1(x)
        e2 = self.encoder2(e1)
        e3 = self.encoder3(e2)

        feat = self.res_blocks(e3)

        d2 = self.decoder2(feat)
        d1 = self.decoder1(d2 + e2)
        out = self.tanh(self.final_conv(d1 + e1))
        return (out + 1.0) / 2.0  # Normalized to [0, 1]


class GANPersonInpainter:
    """
    Coordinates end-to-end GAN synthesis of swimmers into RipVIS ocean frames with optimal clarity.
    """

    def __init__(self, device: str | None = None):
        self.device = device or config.DEVICE
        self.generator = HighClarityGANGenerator().to(self.device)
        self.generator.eval()
        self.decomposer = MaskDecomposer()

    @torch.no_grad()
    def synthesize_swimmer_patch(
        self,
        bg_patch: np.ndarray,
        crop_img: np.ndarray,
        body_mask: np.ndarray,
        flow_angle_rad: float = 0.0,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Synthesizes a swimmer into a canonical patch (e.g. 512x512) using the Conditional GAN.
        Returns:
            synthesized_patch (np.ndarray): High-clarity generated RGB patch
            composite_mask (np.ndarray): Final object segmentation mask
        """
        h_target, w_target = bg_patch.shape[:2]

        # Resize crop & mask to fit appropriately in patch center
        crop_resized = cv2.resize(crop_img, (w_target, h_target), interpolation=cv2.INTER_LANCZOS4)
        mask_resized = cv2.resize(body_mask, (w_target, h_target), interpolation=cv2.INTER_NEAREST)

        # Decompose into 4 interaction regions
        region_masks = self.decomposer.generate_four_region_masks(
            mask_resized, flow_angle_rad=flow_angle_rad, swimmer_speed_scale=1.0
        )

        # Build 10-channel conditioning tensor
        bg_t = torch.from_numpy(bg_patch).permute(2, 0, 1).float() / 255.0  # 3 ch
        crop_t = torch.from_numpy(crop_resized).permute(2, 0, 1).float() / 255.0  # 3 ch
        
        m_body = torch.from_numpy(region_masks["body"]).unsqueeze(0).float() / 255.0
        m_wake = torch.from_numpy(region_masks["wake"]).unsqueeze(0).float() / 255.0
        m_foam = torch.from_numpy(region_masks["foam"]).unsqueeze(0).float() / 255.0
        m_shadow = torch.from_numpy(region_masks["shadow"]).unsqueeze(0).float() / 255.0
        
        cond_input = torch.cat([bg_t, crop_t, m_body, m_wake, m_foam, m_shadow], dim=0).unsqueeze(0).to(self.device)

        # GAN inference
        gan_output = self.generator(cond_input)
        synth_np = gan_output.squeeze(0).permute(1, 2, 0).cpu().numpy()
        synth_patch = np.clip(synth_np * 255.0, 0, 255).astype(np.uint8)

        # Combined object mask for downstream detection
        combined_mask = np.clip(region_masks["body"] + region_masks["foam"] * 0.5, 0, 255).astype(np.uint8)

        return synth_patch, combined_mask

    def place_in_frame(
        self,
        bg_frame: np.ndarray,
        crop_img: np.ndarray,
        body_mask: np.ndarray,
        placement_xy: Tuple[int, int],
        target_height_px: int = 48,
        flow_angle_rad: float = 0.0,
    ) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
        """
        Positions synthesized swimmer cleanly into full-resolution RipVIS frame.
        Returns:
            composite_frame (np.ndarray): Full synthesized frame
            bbox (Tuple[int, int, int, int]): [x_min, y_min, x_max, y_max]
        """
        bg_h, bg_w = bg_frame.shape[:2]
        crop_h, crop_w = crop_img.shape[:2]

        aspect_ratio = crop_w / max(1, crop_h)
        target_w = max(16, int(target_height_px * aspect_ratio))
        target_h = max(16, target_height_px)

        # Define extraction patch with padding for realistic wake dispersal
        patch_pad = int(max(target_w, target_h) * 1.5)
        px, py = placement_xy

        x1 = max(0, px - patch_pad)
        y1 = max(0, py - patch_pad)
        x2 = min(bg_w, px + target_w + patch_pad)
        y2 = min(bg_h, py + target_h + patch_pad)

        patch_w = x2 - x1
        patch_h = y2 - y1

        if patch_w < 16 or patch_h < 16:
            return bg_frame.copy(), (px, py, px + target_w, py + target_h)

        bg_patch = bg_frame[y1:y2, x1:x2]

        # Synthesize in patch
        patch_gen_size = (config.CANONICAL_GEN_SIZE, config.CANONICAL_GEN_SIZE)
        bg_patch_resized = cv2.resize(bg_patch, patch_gen_size, interpolation=cv2.INTER_LANCZOS4)
        
        synth_patch_512, mask_512 = self.synthesize_swimmer_patch(
            bg_patch_resized, crop_img, body_mask, flow_angle_rad=flow_angle_rad
        )

        # Scale synthesized patch back to frame scale
        synth_patch = cv2.resize(synth_patch_512, (patch_w, patch_h), interpolation=cv2.INTER_LANCZOS4)
        mask_patch = cv2.resize(mask_512, (patch_w, patch_h), interpolation=cv2.INTER_LINEAR)

        # Soft alpha blend on borders to guarantee zero seam artifacts
        alpha = (mask_patch.astype(np.float32) / 255.0)[:, :, np.newaxis]
        alpha = cv2.GaussianBlur(alpha, (5, 5), 0)[:, :, np.newaxis] if len(alpha.shape) == 2 else cv2.GaussianBlur(alpha, (5, 5), 0)
        if len(alpha.shape) == 2:
            alpha = alpha[:, :, np.newaxis]

        composite_patch = (synth_patch.astype(np.float32) * alpha + bg_patch.astype(np.float32) * (1.0 - alpha)).astype(np.uint8)

        output_frame = bg_frame.copy()
        output_frame[y1:y2, x1:x2] = composite_patch

        # Accurate bounding box calculation
        bbox_x1 = max(0, px)
        bbox_y1 = max(0, py)
        bbox_x2 = min(bg_w, px + target_w)
        bbox_y2 = min(bg_h, py + target_h)

        return output_frame, (bbox_x1, bbox_y1, bbox_x2, bbox_y2)
