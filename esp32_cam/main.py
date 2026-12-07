# main.py - 轻量稳定版（仅 /stream + /capture）
import socket
import time
import network
import camera
import gc

_wlan = network.WLAN(network.STA_IF)
if not _wlan.isconnected():
    print("WiFi not connected; HTTP service not started.")
    raise SystemExit
print("WiFi IP:", _wlan.ifconfig()[0])

# ===== 摄像头初始化 =====
camera.init(0, format=camera.JPEG)
camera.framesize(camera.FRAME_VGA)   # 640x480
camera.quality(15)                   # 越小越清晰
camera.brightness(0)
camera.contrast(0)
camera.speffect(camera.EFFECT_NONE)
camera.flip(0)
camera.mirror(1)

def html_page():
    return (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n"
        b"Connection: close\r\n\r\n"
        b"<html><head><title>ESP32-CAM</title></head>"
        b"<body><h3>ESP32-CAM Stream</h3><img src=\"/stream\" /></body></html>"
    )

def stream_response():
    return b"HTTP/1.1 200 OK\r\n" \
           b"Cache-Control: no-store, no-cache, must-revalidate, max-age=0\r\n" \
           b"Pragma: no-cache\r\n" \
           b"Content-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n"

HOST = "0.0.0.0"
PORT = 81

srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind((HOST, PORT))
srv.listen(1)
srv.settimeout(1)

print("视频流已启动：http://<ESP32-IP>:81/stream")
print("单帧抓取：http://<ESP32-IP>:81/capture")

while True:
    try:
        cl, addr = srv.accept()
    except OSError:
        continue

    cl.settimeout(3.0)
    try:
        req = cl.recv(1024)
    except OSError:
        cl.close()
        continue

    if b"/capture" in req:
        try:
            buf = camera.capture()
            cl.send(b"HTTP/1.1 200 OK\r\n")
            cl.send(b"Content-Type: image/jpeg\r\n")
            cl.send(b"Content-Length: " + str(len(buf)).encode() + b"\r\n")
            cl.send(b"Connection: close\r\n\r\n")
            cl.send(buf)
        except Exception:
            pass
        cl.close()
        gc.collect()
        continue

    if b"/stream" in req:
        cl.send(stream_response())
        try:
            while True:
                buf = camera.capture()
                cl.send(b"--frame\r\n")
                cl.send(b"Content-Type: image/jpeg\r\n")
                cl.send(b"Content-Length: " + str(len(buf)).encode() + b"\r\n\r\n")
                cl.send(buf)
                cl.send(b"\r\n")
                time.sleep(0.2)  # 控制帧率
        except Exception:
            cl.close()
    else:
        cl.send(html_page())
        cl.close()

    gc.collect()

