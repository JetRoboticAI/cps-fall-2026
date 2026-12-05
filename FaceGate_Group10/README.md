# FaceGate_Group10 — Raspberry Pi face recognition and access feedback

An English browser workspace for ELEGOO camera capture, local face enrollment and recognition,
MQTT task processing, SG90 servo movement, and passive-buzzer feedback.

## Quick start after cloning

Group 10 course submission. This folder contains the standalone FaceGate application. On Raspberry Pi OS
64-bit / Debian Trixie ARM64, install Python venv support and a C compiler if needed:

```sh
sudo apt-get install -y python3-venv build-essential
```

From the cloned course repository directory:

```sh
cd FaceGate_Group10
sh run.sh setup
sudo python3 scripts/start_hardware.py
sh run.sh start
```

Open **http://127.0.0.1:8080** in the Raspberry Pi browser. The UI stays in English.
`setup` downloads the mesh browser runtime and model, prepares a local Mosquitto broker,
and downloads/checks/builds pigpio v79 without installing a system service. UniFace downloads
and verifies its recognition and preview weights on first application startup.
Internet is needed for initial setup/model downloads; inference then runs locally.

Connect Pi Wi-Fi to the ELEGOO hotspot. The camera defaults to `http://192.168.4.1`.
Motor wiring: SG90 signal → physical pin12 (BCM18), VCC → pin2, GND → pin6.
Buzzer wiring: S → pin16 (BCM23), + → pin1 (3.3V), − → pin9.
For an independently powered servo, share ground with the Pi and do not connect the external
supply positive to the Pi's 5V rail.

| Recognition outcome | Buzzer | Servo |
|---|---|---|
| Matched | Two short 2 kHz tones | 1000 → 2000 µs, hold 2 seconds, return to 1000 µs |
| Unknown / recognition error, including no face or multiple faces | One long 2 kHz tone | No servo command |

Ordinary SG90 travel is limited: this project does **not** promise 270° motion. Pulse widths
must be calibrated to the mechanical installation. The browser's **Device feedback** switch
can disable all physical feedback. Preview refreshes and enrollment do not actuate hardware.

Source control excludes face data, SQLite databases, logs, virtual environments, compiled
binaries, downloaded model weights/browser runtimes, and development screenshots.
Detailed implementation and operating notes follow in Chinese.


打开浏览器即可完成 ELEGOO 摄像头预览、人脸录入、识别、人员管理和 MQTT 消息查看。
不需要 Node、Docker 或云端账户。一个 Python Web 服务 + 一个本机 Mosquitto 消息代理即可运行。

## 现在直接使用

浏览器打开 **http://127.0.0.1:8080**（在这台树莓派上打开）。

1. 树莓派 Wi-Fi 连接 ELEGOO 热点，摄像头默认地址 `http://192.168.4.1`。
2. 在“识别工作台”选择 ELEGOO 相机或上传 JPEG/PNG。
3. 填写人员 ID，点击“录入人脸”。同 ID 再次录入会要求确认并更新原模板。
4. 点击“识别当前人脸”，或开启“连续识别”。识别不需要填写 ID。
5. “人员管理”可以更新、删除人员，或导入旧项目数据库中的人员。
6. “操作与 MQTT”可以查看操作结果和实际 MQTT 命令、结果消息。

界面使用英文。密集网格/关闭模式每 3 秒获取一次快照；轻量五点模式目标刷新间隔为 200 ms（最高约 5 fps），实际帧率受相机取图和检测耗时影响。前一帧完成后才请求下一帧，不堆积并发请求，出错时退回 3 秒重试。预览不是高帧率视频。相机模式下点击录入/识别会重新拍摄。
上传模式使用所选照片。连续识别每次完成后再等待 3 秒，不会同时堆积多个识别请求；
切换到后台标签页后停止连续识别。没有检测到脸或出现多张脸时不会录入。

### 三种叠加模式

- **密集网格**：MediaPipe Face Landmarker，在浏览器用 CPU/WASM 检测 478 个真实面部关键点并绘制三角网格。
- **轻量五点**：使用独立的 UniFace SCRFD 500M 检测器，320×320 输入、单线程 ONNX 推理，仅运行人脸框和五点检测，不执行 MediaPipe 网格推理。
- **关闭叠加**：仅显示原始照片，不运行任何预览关键点检测。

网格仅用于可视化，不参与身份匹配。首次选择密集网格需要从本机加载 WASM 和模型，
无需 CDN。关闭/轻量模式不会启动密集网格推理；如果本页已经加载过模型，其内存会在关页时释放。
所有识别使用原始照片，叠加线条不会进入人脸特征。

## 启动与停止

```sh
cd /path/to/cps-fall-2026/FaceGate_Group10
sh run.sh start
sh run.sh status
sh run.sh stop
sh run.sh restart
sh run.sh logs
```

服务在后台运行，关闭终端不会停止。不会开机自动启动。原项目 8000 端口的服务独立保留。
新项目使用 `8080` 端口，不会替换旧服务。

首次在新的 Raspberry Pi OS 64 位环境安装（需要网络）：

```sh
sh run.sh setup
sh run.sh start
```

`setup.py` 创建 `.venv`、安装锁定 Python 依赖、下载本地浏览器网格运行库与模型，
并使用 Debian 的 `apt-get download` / `dpkg-deb` 将 Mosquitto 提取到 `.broker/`，下载并校验 pigpio v79 源码后在 `.servo/` 编译。
Mosquitto 提取不需要 sudo，不修改系统服务。该 broker 安装脚本针对当前 Raspberry Pi OS / Debian Trixie ARM64；
在其他操作系统上可自行安装 Mosquitto，并配置 `MQTT_HOST` / `MQTT_PORT` 使用已有代理。
UniFace 身份模型首次启动时自动下载到 `models/`。

## 简单的代码结构

```text
app.py                 Web 页面、API、轻量预览检测、应用组装
workflow.py            SQLite 人员/任务、相机拍照、录入与识别操作
mqtt_bus.py            MQTT 命令/结果、工作线程、消息去重
face_service/          人脸特征提取、余弦匹配与事务存储核心
static/                原生 HTML / CSS / JavaScript 界面，无前端编译
manage.py / run.sh     后台启动和停止
setup.py               首次安装
mosquitto.conf         本机 MQTT 配置
requirements.txt      Python 依赖
```

`face_service/app.py` 保留原 HTTP 接口和原有回归测试，便于旧客户端继续调用。
新浏览器界面的人员写操作、录入与识别均走 MQTT；硬件启用开关通过 HTTP 保存配置。

## MQTT 确实参与业务流程

```text
浏览器 POST /api/jobs
    → SQLite 保存任务与临时上传照片
    → gateway 发布 facegate/commands（只发送任务 ID 和过期时间）
    → Mosquitto
    → worker 收到命令，事务领取任务
    → 拍照/人脸提取/SQLite 录入或匹配
    → SQLite 保存结果，并清除任务中的临时照片
    → worker 发布 facegate/results
    → gateway 接收结果，界面“MQTT 消息”显示
```

界面轮询任务和系统状态，避免浏览器直接持有 broker 凭据。若 broker 离线，浏览器操作返回 503，
不会绕过 MQTT 偷偷执行。操作结果保存在 SQLite，结果消息丢失或页面刷新后仍能查看记录。

| Topic | 方向 | QoS / retained | 内容 |
|---|---|---|---|
| `facegate/commands` | gateway → worker | 1 / false | 请求 ID、过期时间；外部命令可包含 action/user_id |
| `facegate/results` | worker → gateway/订阅者 | 1 / false | ID、HTTP 状态、业务结果、时间 |
| `facegate/status` | worker → 订阅者 | 1 / true | 在线状态；Last Will 报告意外离线 |
| `facegate/hardware` | worker → gateway/订阅者 | 1 / false | 硬件动作、蜂鸣模式、成功/错误状态 |

QoS 1 可能重复投递，因此使用 SQLite 的任务 ID 和原子领取避免重复执行。
不重放收到的 retained 命令，过期命令会忽略/失败；队列和上传大小有上限。
服务重启会将未完成任务标记为中断，用户手动重试，不自动重做录入/删除。

外部设备/调试程序也可以发布拍照识别命令，`id` 为唯一请求 ID：

```json
{
  "id": "a-unique-request-id",
  "action": "recognize",
  "source": "camera",
  "expires_at": 1794181800
}
```

**`expires_at` 必须替换为当前 Unix 时间加 120 秒**（上例数字仅说明格式）。
外部命令默认只允许 camera 来源，图片不会放进 MQTT 消息；照片上传通过 HTTP，
MQTT 消息只引用数据库任务。`enroll` 命令另需 `user_id`，其他操作为 `delete`、`import`。
相同请求 ID 不会重复执行。终端调试示例（按 Ctrl+C 停止订阅）：

```sh
export LD_LIBRARY_PATH="$PWD/.broker/root/usr/lib/aarch64-linux-gnu"
.broker/root/usr/bin/mosquitto_sub -h 127.0.0.1 -t 'facegate/#' -v
```

浏览器和 broker 默认只监听本机回环地址。当前项目已接入本机 SG90 和蜂鸣器，尚未实现远程登录权限系统。
识别结果的 `hardware` 字段单独报告硬件执行情况；若需其他设备直接连接 broker，
应配置一个带认证、可从局域网访问的 broker，再设置下面的 MQTT 环境变量。

## 核心识别行为

- RetinaFace MobileNet 0.25 检测、ArcFace MobileNet 提取 512 维特征，CPU 推理。
- JPEG/PNG 中必须恰好一张脸；请求体最大 5 MiB。
- 特征 L2 归一化，余弦相似度默认阈值 **0.6**，该值不是概率。
- 每个 `user_id` 一份当前模板；重新录入同时原子替换原图和特征，失败保留旧数据。
- 不同模型版本/权重/预处理模板不混比；不兼容时需重新录入。
- 空库/低于阈值返回 `unknown`，查询照片不进入人员库。
- 上传照片会临时存在任务表中，完成、过期或重启中断后清除；录入原图按原逻辑保存在人员库。

## 数据、配置与旧项目

新数据：`data/faces.sqlite3`；模型：`models/`；日志：`data/web.log`、`data/mqtt.log`。
任务历史保存在 SQLite，界面显示最近 40 条；最近 MQTT 消息为内存记录，重启后清空。
旧项目源码、模型和数据库不被修改。“导入旧项目人员”只读旧库，复制缺失人员，同 ID 跳过。
删除用户会删除当前照片与特征，历史操作中的用户 ID 仍保留。

通过环境变量配置，设置后重启服务：

| 变量 | 默认值 |
|---|---|
| `CAMERA_URL` | `http://192.168.4.1` |
| `DATABASE_PATH` | 本目录 `data/faces.sqlite3` |
| `UNIFACE_CACHE_DIR` | 本目录 `models/` |
| `FACE_MATCH_THRESHOLD` | `0.6` |
| `MQTT_HOST` / `MQTT_PORT` | `127.0.0.1` / `1883` |
| `MQTT_PREFIX` | `facegate` |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | 未设置（本机 broker） |
| `LEGACY_DATABASE_PATH` | `../SEP769-main/facial_recognition_service/data/faces.sqlite3` |

例如：`CAMERA_URL=http://192.168.4.1 sh run.sh restart`。
请使用一个 Web worker；启动脚本已经设置为单 worker，内部工作线程串行执行识别。

## 验证

```sh
.venv/bin/python -m pytest -q
```

包括原识别/API/存储行为、MQTT 真实命令及结果、重复消息去重、队列上限、
任务过期/重启、临时照片清除、旧库导入保护和离线拒绝等。
真实 MQTT 测试要求本机 broker 已启动，否则该测试跳过。

浏览器验收使用 Chromium：摄像头取图、478 点网格、上传样例照片录入与自匹配、删除、
MQTT 消息与移动端布局。自匹配只验证流程，不能代替不同照片、不同人员的识别准确率评估。
MediaPipe XNNPACK 初始化可能向浏览器控制台输出 INFO，属于正常信息。

参考：[MediaPipe Face Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/face_landmarker)、
[Paho MQTT Python](https://eclipse.dev/paho/clients/python/docs/)、
[Mosquitto 配置](https://mosquitto.org/man/mosquitto-conf-5.html)。

## 轻量预览性能优化

轻量模式使用 SCRFD 500M / 320；录入和身份识别仍使用 RetinaFace MobileNet 0.25 / 640
与 ArcFace MobileNet，模板标识和旧人员兼容性不变。预览检测与身份识别使用独立的模型实例和锁。
320 输入适合近距离预览，远处小脸可能漏检；身份识别仍使用 640 输入。

在本机、单脸/双脸/空白三张测试图、每张预热后重复 5 次的中位数：

| 检测配置 | 耗时 |
|---|---|
| RetinaFace MobileNet 0.25 / 640，默认线程 | 416.87 ms |
| RetinaFace MobileNet 0.25 / 320，单线程 | 108.02 ms |
| SCRFD 500M / 320，单线程 | 94.38 ms |
| CenterFace / 320，单线程 | 261.90 ms |

这仅是该设备、该组输入下的检测耗时，不是整体相机帧率或准确率评估。
配置变化同时包括检测模型、输入尺寸和线程数。基准测试输出不包含在提交代码中。
可用自己的照片重测：

```sh
.venv/bin/python scripts/benchmark_detectors.py --image /absolute/path/photo.jpg
```

候选模型按 UniFace 注册表下载并校验权重。离线使用前，首次启动应完成 SCRFD 权重下载。
模型说明：[UniFace detection](https://yakhyo.github.io/uniface/modules/detection/)。

## SG90 舵机诊断（独立于人脸识别）

普通 180° SG90：棕/黑线接物理针脚 6（GND），红线接针脚 2（5V），
橙/黄线接针脚 12（BCM GPIO18）。网页和 MQTT 识别任务已接入舵机/蜂鸣器反馈。

原 `lgpio` 软件定时测试出现抖动，测试脚本已改为 pigpio DMA 定时控制，
不会回退到软件 PWM。pigpio v79 官方源码和编译结果位于本目录 `.servo/`，
无需修改系统安装。后台驱动需要 root 权限访问硬件；在树莓派终端启动一次：

```sh
sudo python3 scripts/start_hardware.py
```

启动脚本使用 `-l` 仅允许本机客户端，并通过 `-x 0x840000` 仅允许更新 BCM GPIO18、GPIO23。
如果先前只启用了 GPIO18，脚本会检查当前无动作后重启本项目的 pigpio 驱动。
启动后台驱动本身不会命令舵机转动。然后先测试中位，再测试小幅摆动：

```sh
python3 scripts/test_servo.py --center-only
python3 scripts/test_servo.py
```

脚本结束会停止 PWM，不能切断针脚 2 的 5V 供电。
DMA 定时可以减少软件调度引起的抖动，不能修复供电、接线、堵转或舵机硬件问题。
若使用独立稳压 5V 电源：舵机红线只接外部 5V 正极，棕/黑线接外部负极，
并将外部负极与树莓派 GND 共地；信号仍接 GPIO18。
不要把独立电源正极与树莓派针脚 2 相连。

来源：[pigpio v79](https://github.com/joan2937/pigpio/tree/v79)。

## 人脸识别后的硬件联动

普通 SG90 不支持 270° 定位。本项目使用用户已确认并测试的脉宽范围：
静止/关门位置 **1000 µs**，动作/开门位置 **2000 µs**；实际角度取决于机械安装和校准。
没有位置传感器，因此程序只能报告命令与周期是否完成，不能验证真实门位。

| 识别结果 | 蜂鸣器（BCM23，物理16） | SG90（BCM18，物理12） |
|---|---|---|
| `matched` | 2 次 2 kHz 短音，各 0.12 秒，间隔 0.12 秒 | 从 1000 平滑移动到 2000 µs，保持 2 秒，再回 1000 µs，最后停止 PWM |
| `unknown`（包括空人员库） | 1 次 2 kHz 长音，0.8 秒 | 不发送任何舵机命令 |
| 无人脸/多人脸/相机错误/模型错误等已执行的识别任务失败 | 1 次 2 kHz 长音，0.8 秒 | 不发送舵机命令 |
| 预览、录入、更新、删除、导入 | 不响 | 不动作 |

规则由 MQTT worker 在有效识别后执行，任务完成后返回 `result.hardware`，
同时发布 `facegate/results` 和 `facegate/hardware`。硬件异常不会抹掉身份匹配结果，
界面单独显示硬件错误。相同 MQTT 任务 ID 的重复消息不会重复执行动作。
旧版直接上传 `/api/v1/faces/recognize` 是仅识别的兼容接口；需要硬件动作时使用网页或 `/api/jobs`。

网页新增 **Servo & buzzer** 状态和 **Hardware feedback** 开关。关闭后只做识别；
该开关保存在 `hardware.json`。动作期间不能切换，需等舵机返回后再操作。
识别任务串行执行，连续识别等待本次动作完成后再进行下一次请求。

`hardware.json` 中可调整开关、已验证范围内的两个舵机脉宽、保持时间和蜂鸣时长。
舵机配置只接受 1000–2000 µs，避免将普通 SG90 当作 270° 舵机使用。
在网页修改启用开关立即生效；手动修改其他配置后运行 `sh run.sh restart`。

连接：SG90 GND→物理6，VCC→物理2，信号→物理12；
蜂鸣器 -→物理9，+→物理1（3.3V），S→物理16。蜂鸣器按已验证能发声的 2 kHz PWM 控制。

重启树莓派后，先运行上面的 `sudo python3 .../start_hardware.py`，再运行 `sh run.sh start`。
无需让整个 Web 服务以 root 运行。若 pigpio 不在线，网页显示 Driver offline，识别可继续，
硬件执行会报告错误。关闭 Web 服务不会关闭独立 pigpio 驱动，也不会切断舵机 5V 电源。

### 界面与失败反馈更新

界面保持英文，采用暖白、石灰灰与低饱和鼠尾草色，统一 SVG 图标、间距及控件尺寸。
桌面侧栏在手机上改为顶部导航；相机、操作、结果在窄屏纵向排列。
Device feedback 的详细参数可以展开查看。该视觉改版不更改识别模型、快速预览节奏或 MQTT 传输。

识别失败反馈统一在 MQTT worker 的结果边界执行：成功匹配两声短音加舵机动作；
未匹配或实际执行的识别任务发生任何错误（包括无人脸、多人脸、相机/模型错误），
一声长音且不发送舵机命令。保留原错误码和 HTTP 状态，同时附上硬件执行结果。
预览刷新、未提交的表单校验、MQTT 离线时被拒绝的请求，以及录入/删除等非识别操作不触发蜂鸣。
关闭 Hardware feedback 时仍不驱动任何硬件。

舵机行程从原 1500–2000 µs 扩为 1000–2000 µs，脉宽跨度是原来的两倍。
这同时改变静止位置为 1000 µs；实际角度依赖舵机校准和机械安装，不承诺 180° 或 270°。
