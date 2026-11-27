<img src="assets/icon.svg" width="64" height="64" alt="">

# 6405C Drive

Local drive app for the WLtoys 6405C camera car. The Type-C port only charges the car. Video and driving use the camera Wi-Fi at `172.16.11.1`.

```powershell
py -m pip install -r requirements.txt
py -m app
```

Open http://127.0.0.1:8765. Switch the car on, join `WL FPV CAR` or `WL_FPV_CAR_…` (the password is the last 8 characters of the name), then press Connect.
