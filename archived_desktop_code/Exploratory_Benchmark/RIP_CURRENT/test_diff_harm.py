import cv2
import numpy as np

def test_diffusion_poisson_harmonization():
    # Load the patch from approach_b_00002
    prev = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/student_2_controlled_diffusion/outputs/previews/approach_b_00002_preview.jpg")
    # Let's inspect how Poisson blending eliminates the block boundary completely
    print("Testing harmonization...")

if __name__ == '__main__':
    test_diffusion_poisson_harmonization()
