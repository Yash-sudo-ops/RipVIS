import cv2
import numpy as np

def test_water_mask(img_path):
    img = cv2.imread(img_path)
    if img is None:
        print("Could not load", img_path)
        return
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hue = hsv[..., 0]
    sat = hsv[..., 1]
    val = hsv[..., 2]
    b, g, r = cv2.split(img)

    is_water_hue = (hue >= 35) & (hue <= 140)
    is_water_color = (b.astype(int) + g.astype(int) > r.astype(int) * 1.5) & (b.astype(int) > r.astype(int) * 0.85)
    not_sand = (r.astype(int) < 165) & (val < 220) & (val > 30)
    
    water_mask = is_water_hue & is_water_color & not_sand
    
    # Sand should NOT be in water_mask
    print(f"{img_path}: total water pixels = {np.sum(water_mask)} / {h*w} ({100.0 * np.sum(water_mask) / (h*w):.1f}%)")
    
    # Check top 30% (where sand was in approach_a_00002.jpg)
    top_water = np.sum(water_mask[:int(h*0.35), :])
    print(f"Water pixels in top 35% (sand zone): {top_water}")

if __name__ == '__main__':
    test_water_mask("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/student_1_physics_compositing/outputs/images/approach_a_00002.jpg")
    test_water_mask("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg")
