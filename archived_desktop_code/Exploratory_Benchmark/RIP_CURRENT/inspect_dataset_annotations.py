import json
from pathlib import Path

with open('/home/cvl_project_ss26_dumitriu/Desktop/Videos/dataset_annotations.json') as f:
    data = json.load(f)

print("Type of data:", type(data))
if isinstance(data, dict):
    print("Keys count:", len(data.keys()))
    print("First 5 keys:", list(data.keys())[:5])
    first_k = list(data.keys())[0]
    print(f"Sample under '{first_k}':", data[first_k])
elif isinstance(data, list):
    print("Length:", len(data))
    print("Sample item 0:", data[0])
