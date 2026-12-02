import cv2
import numpy as np

img = cv2.imread('data/ripvis_backgrounds/video_106_frames_frame_0000.jpg')
h, w = img.shape[:2]

p1 = img[590-100:590+100, 1050-100:1050+100]
p2 = img[660-100:660+100, 1150-100:1150+100]

cv2.imwrite('test_p1.jpg', p1)
cv2.imwrite('test_p2.jpg', p2)
print("Saved test_p1.jpg and test_p2.jpg")
