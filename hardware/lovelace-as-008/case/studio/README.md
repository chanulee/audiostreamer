# LOVELACE 렌더 스튜디오

케이스 디자이너의 조립 모델(상판·하판·버튼·M2 나사·너트)과 정밀 PCBA를 GPU 경로 추적
(three.js r187 + three-gpu-pathtracer 0.0.28)으로 렌더합니다. 단위는 mm, 카메라는 실제
초점 거리·조리개(f/1.4–32)를 쓰므로 피사계 심도가 실물 크기 그대로입니다.

```sh
../../rendering/.venv/bin/python ../case_server.py --port 8879   # 디자이너와 같은 서버
```

1. `http://localhost:8879/case.html`에서 케이스를 맞춘 뒤 **렌더 스튜디오로 →**
   (조립 GLB를 `out/assembly.glb`에 저장하고 `studio/studio.html`을 엽니다).
2. 스튜디오에서 카메라 프리셋·조명 리그·재질을 고르고 **● 렌더 & 저장**:
   화면과 같은 구도로 긴 변 960–5760 px PNG를 원하는 샘플 수까지 누적해 내려받습니다.
   Esc는 중단하고 그때까지의 이미지를 저장합니다. 투명 배경 PNG도 됩니다.
   다른 조립 GLB(디자이너의 "전체 모델 GLB")는 화면에 끌어다 놓아도 됩니다.

- PCBA: `export_pcba.py`가 KiCad 보드에서 직접 만듭니다. 부품은 STEP의 XCAF 면 색을
  그대로 메시로 옮기고(모델당 메시 하나, 배치마다 노드 하나), 보드 윗면·밑면은 동박·솔더
  마스크 개구·실크 마스크(`board-top.png`, `board-bottom.png`)를 스튜디오가 알베도·
  거칠기·금속도·노멀 맵으로 합성합니다. 그래서 마스크 색, 실크 색, ENIG/HASL을 다시
  내보내지 않고 바꿉니다. 보드가 바뀌면:
  `../../rendering/.venv/bin/python export_pcba.py`
- 조명: 절차적 HDR 환경(2048×1024 float)에 소프트박스를 그립니다(방위·고도·크기·세기·
  색온도·가장자리). 리그 프리셋 5개, Poly Haven HDRI(2k, 인터넷 필요)도 고를 수 있습니다.
  경로 추적은 환경 맵 중요도 샘플링을 쓰므로 작은 강한 소프트박스도 빨리 수렴합니다.
- 케이스 재질: 매트 PLA, 새틴 PETG, 실크 PLA, 소프트터치, SLA 레진, 세라믹, 알루미늄,
  반투명·투명(투과, PCBA가 비침). FDM 프리셋은 레이어 결 노멀 맵을 얹습니다. 결은 형상이
  아니라 텍스처(빛 반사)이고, 64층마다 높이·출렁임이 조금씩 다르며 윗면은 45° 표면 선,
  둘레 이음새는 뒤쪽(Z-seam)입니다. "얼룩·지문"은 거칠기 맵(지문·닦은 자국은 더 반짝,
  스크래치는 더 거칠게)이고 0이면 균일합니다.
- 디노이즈는 기본으로 꺼져 있습니다. 1024 spp 같은 높은 샘플에서 디노이저는 노이즈와 함께
  표면 질감을 지워서 밀랍처럼 매끈하게 만듭니다.
- 미리보기(래스터) 모드는 같은 환경 + 그림자 맵으로 빠르게 구도를 잡을 때 씁니다.
- 브라우저가 CDN(jsdelivr)에서 three.js와 경로 추적기를 받으므로 첫 실행에는 인터넷이
  필요합니다. 설정은 브라우저 localStorage에 남습니다.

## 엔진과 성능 (Apple Silicon)

- 기본 엔진은 **WebGPU**입니다(헤더의 "WebGPU · Metal / WebGL", 주소 `?backend=webgl`로도 전환).
  Apple GPU에서 WebGPU는 Metal로 바로 가고, 경로 추적은 compute 커널(웨이브프론트)로 돕니다.
  WebGPU가 없는 브라우저는 자동으로 WebGL로 갑니다.
- **화면 해상도 "CSS 픽셀 + 업스케일"**(기본): Retina에서 픽셀 1/4만 추적하고 FSR로 키웁니다.
- **OIDN 디노이저**(WebGPU): 미리보기 샘플(기본 128)이 다 차면 알베도·노멀로 안내되는 신경망
  디노이저가 GPU에서 돕니다. 가중치 `vendor/oidn/rt_hdr_alb_nrm.tza`(Apache-2.0, OIDN).
  최종 렌더에서도 켤 수 있습니다.
- 분해 슬라이더는 WebGPU에서 BVH를 다시 짓지 않고 변환만 갱신합니다.
- 피사계 심도: 두 추적기 모두 조리개를 미터 단위로 계산해서, mm 장면에서 예전에는 심도가
  1000배 얕게(사실상 꺼진 상태) 나왔습니다. 이제 실제 렌즈와 같습니다(기본 f/16; 85 mm,
  30 cm 거리에서 피사계 심도 약 12 mm). 제품 전체가 또렷해야 하면 f/22–32를 쓰세요.
- "⏱ 벤치마크": 1280×720, 디노이즈·업스케일 없이 초당 샘플 수를 잽니다. 창이 가려지면
  브라우저가 프레임을 줄여서 값이 낮게 나옵니다.

M1 Max(GPU 24코어)에서 잰 값 (2026-12-03, 기본 장면, 1280×720, 반사 8회, 창이 가려진 상태라
실제보다 낮을 수 있음):

| 엔진 | spp/s | Mpx·spp/s |
|---|---|---|
| WebGL (ANGLE → Metal) | 11.6 | 10.7 |
| WebGPU (Metal, 웨이브프론트) | 8.7–9.7 | 8.0–8.9 |

순수 광선 처리량은 두 엔진이 비슷합니다. 속도 차이는 같은 깨끗함에 필요한 일의 양에서
나옵니다. 깨끗한 화면에 필요한 픽셀·샘플 수(추정): WebGL Retina 원본 1024 spp 대비 WebGPU
CSS 픽셀(1/4) + OIDN 128 spp는 약 1/32입니다.

## 웹사이트 버전 (lovelace-research.com/tools/render)

같은 엔진을 사이트의 도구 UI(영어, ui.css 카드·슬라이더)로 옮긴 것이
`lovelaceresearch.github.io`의 `emex` 브랜치 `web/public/tools/render/`에 있습니다. 서버가
없으므로 기본 모델은 정적 파일이고, 사용자는 GLB를 끌어다 놓아 바꿉니다(기기 밖으로 안 나감).
에셋을 바꾸려면:

```sh
../../rendering/.venv/bin/python export_site_model.py   # ../out/assembly.glb -> assembly.glb (2.4 MB)
```

`export_site_model.py`는 디자이너 GLB에서 PCB 메시(스튜디오가 pcba.glb로 바꿈)를 빼고 같은
위치·법선의 꼭짓점을 합쳐 11 MB를 2.4 MB로 줄입니다. 결과 `assembly.glb`와 `pcba.glb`,
`board-*.png`, `vendor/oidn/`을 사이트의 `tools/render/`에 복사합니다. 엔진 코드를 고치면
사이트의 `app.js`에도 옮겨야 합니다(문구와 UI 연결만 다름).
