import cv2
import numpy as np
from PIL import Image, ImageOps


def preprocess_pil_image(pil_image: Image.Image) -> tuple[np.ndarray, list[str]]:
    """
    Apply deterministic image preprocessing for OCR:
    1. EXIF orientation / rotation normalization
    2. Denoising (bilateral filter)
    3. Contrast enhancement (CLAHE on L-channel)
    4. Safe small-angle deskewing
    Returns (rgb_numpy_array, list_of_applied_steps).
    """
    steps: list[str] = []

    # 1. Rotation / EXIF orientation correction
    oriented = ImageOps.exif_transpose(pil_image).convert("RGB")
    steps.append("exif_orientation")
    rgb = np.array(oriented)

    # 2. Denoising while preserving text edges
    denoised = cv2.bilateralFilter(rgb, d=5, sigmaColor=35, sigmaSpace=35)
    steps.append("denoise")

    # 3. Contrast improvement via CLAHE in LAB color space
    lab = cv2.cvtColor(denoised, cv2.COLOR_RGB2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_ch)
    enhanced_rgb = cv2.cvtColor(cv2.merge((l_enhanced, a_ch, b_ch)), cv2.COLOR_LAB2RGB)
    steps.append("contrast_clahe")

    # 4. Deskewing (only apply for moderate detected skew angles)
    gray = cv2.cvtColor(enhanced_rgb, cv2.COLOR_RGB2GRAY)
    inverted = cv2.bitwise_not(gray)
    _, thresh = cv2.threshold(inverted, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))

    if len(coords) > 50:
        angle = cv2.minAreaRect(coords)[-1]
        if angle < -45:
            angle = -(90 + angle)
        else:
            angle = -angle
        # Only deskew realistic small skew angles to avoid rotating upright text 90 deg
        if 0.5 <= abs(angle) <= 15.0:
            (h, w) = enhanced_rgb.shape[:2]
            center = (w // 2, h // 2)
            matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
            enhanced_rgb = cv2.warpAffine(
                enhanced_rgb,
                matrix,
                (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )
            steps.append(f"deskew({angle:.1f}deg)")

    return enhanced_rgb, steps
