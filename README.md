# 鍩轰簬 Web 鐨勮棰戠洃鎺х鐞嗙郴缁燂紙camera2锛?
鏈」鐩槸涓€涓?Django + 澶?Worker 鐨勮棰戠洃鎺х郴缁燂紝瑕嗙洊浜ら€氬垎鏋愩€佺幆澧冨垎鏋愩€佷汉鍛樺垎鏋愩€佸憡璀︽不鐞嗐€佹櫤鑳藉瓨鍌ㄣ€丟IS 璋冨害銆佽竟缂樿妭鐐逛笌鏃犱汉鏈烘墿灞曡兘鍔涖€?
## 蹇€熷紑濮?
1. 鍒涘缓铏氭嫙鐜骞跺畨瑁呬緷璧栵細

```powershell
python -m venv .venv-traffic
.\.venv-traffic\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

2. 閰嶇疆鐜鍙橀噺锛?
```powershell
Copy-Item .env.production.example .env
```

3. 鍒濆鍖栨暟鎹簱锛?
```powershell
python manage.py migrate
python manage.py createsuperuser
```

4. 鍚姩绯荤粺锛堢ず渚嬶級锛?
```powershell
scripts\run_all_lite.bat
```

5. 璁块棶锛?
- `http://127.0.0.1:8000/`
- `http://127.0.0.1:8000/admin/`

## 鏂囨。鍏ュ彛

- 瀹夎閮ㄧ讲鎵嬪唽锛歚docs/INSTALL_MANUAL.md`
- 婧愮爜閫愭枃浠惰鏄庯細`docs/SOURCE_FILE_DESCRIPTION.md`
- 璁烘枃瀹為獙瀵瑰簲鍏崇郴锛歚docs/THESIS_EXPERIMENT_FILE_MAPPING.md`
- 绯荤粺鍔熻兘鎬昏锛歚SYSTEM_OVERVIEW.md`

## 鐩綍璇存槑锛堟牳蹇冿級

- `monitoring/`锛欴jango 宸ョ▼閰嶇疆銆?- `api/`锛歊EST/WebSocket 鎺ュ彛瀹炵幇銆?- `core/`锛氭牳蹇冩ā鍨嬨€佹不鐞嗕笌缁存姢閫昏緫銆?- `web/`锛氶〉闈㈣矾鐢变笌瑙嗗浘銆?- `tools/`锛氫氦閫?鐜/浜哄憳 Worker 涓庡彔鍔犳湇鍔°€?- `templates/` + `static/`锛氬墠绔ā鏉夸笌闈欐€佽祫婧愩€?- `scripts/`锛氫竴閿惎鍔ㄣ€佸浘琛ㄧ敓鎴愩€佽鏂囪緟鍔╄剼鏈€?- `esp32_cam/`锛欵SP32-CAM 绔▼搴忋€?
## 璇存槑

- `requirements.lock.txt` 涓烘棫鐜閿佸畾鐗堟湰锛坄pip freeze` 瀵煎嚭锛夈€?- `requirements.optional.txt` 涓哄彲閫夊寮轰緷璧栵紙SAHI銆丒asyOCR銆丳addleOCR銆佷汉鑴搞€丷edis 閫氶亾锛夈€?