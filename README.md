# SmartCam Watcher

SmartCam Watcher 是一个运行于 Windows 系统托盘的轻量级摄像头监控工具。它在指定工作时间内检测暗到亮的光线变化和局部移动，并在电脑本地确认画面中是否有人。通过 Telegram Bot，开灯事件发送文字提醒，确认有人时发送低帧率动态画面，也接受手机端的安全远程取图与模式控制命令。

## 功能

- 双模式检测：常态 2 FPS 与短时高帧率检测自动切换
- 区分暗到亮、暗化和局部移动，只对暗到亮发开灯提醒
- OpenCV NanoDet + YuNet 双门槛本地人物识别；画面不上传到识别云服务
- 本地 SFace 人脸比对识别本人：本人出现时不发提醒，并自动暂停检测 90 分钟
- 3 秒触发前缓存与 5 秒触发后画面，提高抓到经过人员的概率
- 自适应告警间隔，减少同一活动造成的重复通知
- Telegram 动态画面告警、命令取图和远程暂停/恢复
- 自动发现 Windows 摄像头，并显示设备友好名称
- 系统托盘控制：暂停/恢复、预览、切换摄像头、测试通知、打开日志
- 按星期和时间段自动启停监控
- Telegram Token 与 Chat ID 独立存放，不进入 Git

## 系统要求

- Windows 10 或 Windows 11（64 位）
- Python 3.10 或更高版本；当前已验证 Python 3.12.10
- 可被 OpenCV/DirectShow 访问的摄像头
- 可以访问 `api.telegram.org` 的网络
- Android 或 iPhone 上安装 Telegram

## 快速安装

在 PowerShell 中进入项目目录：

```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

如果没有 `py` 命令，请先从 [python.org](https://www.python.org/downloads/windows/) 安装 64 位 Python，并在安装时包含 `pip` 和 `venv`。

首次启动：

```powershell
.\venv\Scripts\python.exe main.py
```

当 `camera.device_index` 为 `-1` 时，程序会列出可用摄像头并要求选择；选择结果保存在本地 `config.yaml`。

日常启动可双击 `run.bat`：程序以无控制台方式（`pythonw.exe`）在后台运行，只在系统托盘显示图标，脚本窗口随即关闭。日志写入 `logs/smartcam.log`。首次设置（`device_index: -1`）时 `run.bat` 会保留控制台以便选择摄像头。

### 开机自动启动

- 双击 `install_autostart.bat`：在当前用户的「启动」文件夹创建 `SmartCam Watcher` 快捷方式，登录 Windows 后自动后台运行（无需管理员权限）。
- 双击 `uninstall_autostart.bat`：移除该快捷方式，取消自动启动。

移动项目目录后需要重新运行 `install_autostart.bat`。

## Telegram 设置

1. 在手机 Telegram 中打开带认证标记的 `@BotFather`。
2. 发送 `/newbot`，按提示创建机器人并取得 Bot Token。
3. 在系统托盘菜单选择 **Telegram Setup**。
4. 在打开的 `telegram_credentials.yaml` 中填写：

   ```yaml
   bot_token: "YOUR_BOT_TOKEN"
   chat_id: ""
   ```

5. 在手机上打开自己的机器人，点击 **Start** 或发送 `/start`。
6. 在托盘菜单选择 **Send Telegram Test Alert**。

程序会在只有一个私人会话时自动取得并保存 `chat_id`，随后发送测试图片。重新启动程序后，Bot 会注册命令菜单并开始接收命令。如果机器人收到过多个私人用户的消息，程序会拒绝自动选择，避免把摄像头图片发错人；此时需要手动填写目标 `chat_id`。

完整说明见 [Telegram 设置指南](doc/Telegram_Setup.md)；权限边界、威胁模型和加固建议见 [Telegram 安全指南](doc/Telegram_Security.md)。

> `telegram_credentials.yaml` 已被 Git 忽略。Bot Token 相当于密码，不要提交、截图或发送给他人。也可以使用环境变量 `SMARTCAM_TELEGRAM_BOT_TOKEN` 和 `SMARTCAM_TELEGRAM_CHAT_ID`，其值优先于凭据文件。

## Telegram 手机命令

Bot 只执行 `telegram_credentials.yaml` 中 `chat_id` 对应私人聊天发出的命令，其他聊天会被静默忽略。

| 命令 | 作用 |
|---|---|
| `/photo` | 立即拍摄并发送一张 JPEG 照片 |
| `/clip` | 拍摄并发送默认 5 秒、2 FPS 的动态画面 |
| `/camera` | 循环切换到下一台摄像头；只有一台时保持不变 |
| `/pause` | 暂停自动检测，进入命令取图模式；`/photo`、`/clip` 仍可用 |
| `/auto` | 恢复按 `schedule` 时间表自动检测 |
| `/status` | 查看自动/暂停状态（含本人暂停截止时间）、感应灯及灵敏度、本人参考照片数、摄像头索引和电脑本地时间 |
| `/me` | 确认最近一次人物告警是你本人：从该告警时间起静默 90 分钟（已过期则不静默），并把截图中的人脸保存为参考照片，提高之后的识别率 |
| `/help` | 显示命令列表 |

动态画面在电脑端由连续 JPEG 帧生成 GIF，再通过 Telegram [`sendAnimation`](https://core.telegram.org/bots/api#sendanimation) 发送。这样比直接上传 MJPEG/AVI 更容易在 Telegram 手机端自动播放；Telegram 可能在云端将 GIF 转换为无声 MPEG-4 动画。

## 配置

仓库包含可公开的 `config.yaml`；当前摄像头索引为 `0`。在其他电脑上需要重新选择时，将 `camera.device_index` 改为 `-1`。`config.example.yaml` 是便于恢复默认值的模板。Telegram Token 和 Chat ID 不写入这两个文件。

### 每台电脑的本地配置

不同电脑的摄像头画面不同（有没有天花板灯、人离镜头多远），检测策略需要分别调整。在 `config.yaml` 旁建立 `config.local.yaml`（Git 忽略），其内容按键深度合并到 `config.yaml` 之上：字典逐键合并，列表等其他值整体替换。存在本地文件时，切换摄像头只把与 `config.yaml` 不同的值写回 `config.local.yaml`，共享的 `config.yaml` 保持不变。

例如镜头近距离对着墙、画面里没有天花板灯的电脑：

```yaml
camera:
  frame_width: 1280        # 默认 640x480 常是暗且裁切的画面
  frame_height: 720
detection:
  lighting_state_regions: []          # 无灯区：回退到全画面亮度判定开灯
  lighting_change_min_coverage: 0.6   # 只有大部分画面变化才算开灯，近处人物算移动
  contour_min_area: 2400              # 800 是 640x480 下的值，按面积放大
  person_detection_regions:
  - [0.0, 0.0, 1.0, 1.0]
  - [0.15, 0.0, 0.85, 1.0]
  person_min_box_height_ratio: 0.2    # 低于画面高度 20% 的人物框视为装饰物
  person_upright_max_aspect_ratio: 1.6
```

| 配置项 | 默认值 | 说明 |
|---|---:|---|
| `schedule.start` | `09:00` | 每日监控开始时间 |
| `schedule.end` | `18:00` | 每日监控结束时间，不包含该分钟 |
| `schedule.weekdays` | `[0,1,2,3,4]` | Python 星期编号：周一为 0，周日为 6 |
| `camera.device_index` | `-1` | `-1` 表示首次启动时选择摄像头 |
| `camera.poll_interval_sec` | `0.5` | 模式 A 的采样间隔（秒）；当前为 2 FPS，便于抓住经过人员 |
| `camera.fps_high` | `15` | 模式 B 与调试预览的目标帧率 |
| `camera.frame_width` / `frame_height` | `0` | 采集分辨率；`0` 使用驱动默认值，驱动会选最接近的支持模式 |
| `detection.pixel_threshold` | `25` | 帧差二值化阈值；越低越敏感 |
| `detection.contour_min_area` | `800` | 最小移动轮廓面积；越低越敏感 |
| `detection.brightness_change_threshold` | `25` | 全画面平均亮度变化阈值 |
| `detection.lighting_change_min_coverage` | `0.0` | 未配置灯区时，亮度变化需覆盖的最小画面比例才算开灯，否则按移动处理；`0` 关闭 |
| `detection.lighting_state_regions` | 见配置文件 | 两块固定天花板感应灯区域，坐标为归一化 `x1,y1,x2,y2` |
| `detection.lighting_state_pixel_threshold` | `220` | 灯区内判定为高亮像素的灰度门槛 |
| `detection.lighting_state_min_bright_ratio` | `0.15` | 任一灯区达到此高亮像素比例即视为灯亮 |
| `detection.dark_motion_pixel_threshold_multiplier` | `2.0` | 灯灭时帧差像素门槛倍率（25 → 50） |
| `detection.dark_motion_area_multiplier` | `4.0` | 灯灭时移动轮廓面积门槛倍率（800 → 3200） |
| `detection.evidence_fps` | `2` | 触发前证据缓存帧率 |
| `detection.pre_event_buffer_sec` | `3` | 保留触发前画面的秒数 |
| `detection.person_tracking_duration_sec` | `15` | 移动触发后继续逐帧寻找人物的最长秒数 |
| `detection.evidence_retention_days` | `7` | 自动告警与人物证据图片的本地保留天数 |
| `detection.evidence_cleanup_interval_hours` | `6` | 过期证据图片的检查间隔（小时） |
| `detection.person_model_path` | `models/person_detection_nanodet_2022nov.onnx` | 本地人物识别模型 |
| `detection.person_confidence_threshold` | `0.30` | 人物候选门槛 |
| `detection.person_direct_confidence_threshold` | `0.70` | 任意形状人物框无需人脸即可确认的高门槛 |
| `detection.person_upright_confidence_threshold` | `0.50` | 竖直人物框无需人脸即可确认的中门槛 |
| `detection.person_upright_max_aspect_ratio` | `1.25` | 中置信度框允许的最大宽高比，用于排除横宽的披衣椅子 |
| `detection.face_model_path` | `models/face_detection_yunet_2023mar.onnx` | 低置信度候选的人脸确认模型 |
| `detection.face_confidence_threshold` | `0.60` | 人脸确认门槛 |
| `detection.owner_recognition_enabled` | `true` | 是否启用本人识别 |
| `detection.owner_faces_dir` | `owner_faces` | 本人参考照片目录（Git 忽略） |
| `detection.owner_model_path` | `models/face_recognition_sface_2021dec.onnx` | 本地 SFace 人脸比对模型 |
| `detection.owner_match_threshold` | `0.45` | 与参考照片的余弦相似度门槛；越高越严格 |
| `detection.owner_check_duration_sec` | `4` | 确认有人但未看到本人正脸时，额外等待正脸的秒数 |
| `detection.owner_pause_minutes` | `90` | 识别到本人后暂停自动检测的分钟数 |
| `detection.owner_pause_notify` | `false` | 为 `true` 时暂停前发送一条简短说明 |
| `detection.person_detection_regions` | 见配置文件 | 全图及重点区域，坐标为归一化 `x1,y1,x2,y2` |
| `detection.person_nms_threshold` | `0.3` | 重叠人物框合并阈值，避免同一人出现多个框 |
| `detection.person_min_box_height_ratio` | `0.0` | 忽略高度低于画面此比例的人物框；镜头对着近墙时可排除小装饰物，`0` 关闭 |
| `detection.backoff_intervals_sec` | `[300,900,1800,3600]` | 连续告警的递增抑制间隔 |
| `detection.quiet_reset_sec` | `1800` | 安静后重置告警退避的秒数 |
| `detection.no_person_retry_sec` | `10` | 未识别到人且未发送通知时，下一次检查前的等待秒数 |
| `detection.dark_poll_max_sec` | `4.0` | 房间全黑时的最长采样间隔（秒） |
| `detection.dark_poll_step_min` | `5` | 房间持续全黑时，每隔多少分钟把采样间隔加倍 |
| `telegram.timeout_sec` | `20` | Telegram 读取超时 |
| `telegram.retries` | `3` | 临时失败最大尝试次数 |
| `telegram.command_poll_timeout_sec` | `20` | Bot 命令长轮询时长（秒） |
| `telegram.clip_duration_sec` | `5` | 动态画面时长，限制为 1–10 秒 |
| `telegram.clip_fps` | `2` | 动态画面帧率，限制为 0.5–5 FPS |
| `telegram.clip_max_width` | `640` | 动态画面最大宽度，降低上传体积 |
| `telegram.notify_no_person` | `true` | 移动后未识别到人时是否发文字；`false` 时不发、不计入告警退避并删除触发截图，适合有阳光晃动的画面 |
| `logging.level` | `INFO` | Python 日志级别；排查问题时可临时改为 `DEBUG` 查看每帧移动明细 |

修改摄像头后，程序会把新的 `device_index` 保存到 `config.yaml`，因此 Git 工作区可能显示该文件发生变化。时间、检测阈值和 Telegram 网络参数在下次启动时生效。

## 检测与告警流程

1. 模式 A 每隔 `poll_interval_sec` 读取一帧，并保存最近 3 秒低帧率画面。
2. 程序直接观察两块固定天花板感应灯：由灭到亮分类为 `lighting`，由亮到灭只更新状态；这种区域判定不受窗外日光和摄像头自动曝光影响。
3. 暗到亮立即发送文字提醒，不要求识别到人，也不发送图片。
4. 感应灯亮时使用正常移动门槛；灯灭时像素差门槛提高 2 倍、轮廓面积门槛提高 4 倍，过滤暗环境中的小阴影和曝光变化，但保留大轮廓检测。
5. 移动事件先检查触发前缓存和触发帧；若尚未看到人，摄像头最多继续跟踪 15 秒，以 2 FPS 在本机用 NanoDet 扫描全图和重点区域。70% 以上直接确认；50%–70% 只有竖直人物框可直接确认，横宽候选需要人脸；更低候选也必须通过 YuNet 人脸确认。
6. 跟踪期间一旦确认有人便停止等待，人物框以绿色标出并发送 GIF，同时把最佳人物帧保存为 `logs/person_*.jpg`；完整窗口内仍未识别到人时只发文字。若告警开始时灯亮、跟踪期间灯已熄灭且始终无人，则取消这条待发送通知。
7. 确认有人后，用 YuNet + SFace 将画面中的人脸与 `owner_faces/` 中的本人参考照片比对；未看到正脸时再观察最多 4 秒。识别为本人则不发送任何消息，并暂停自动检测 90 分钟（含开灯提醒）；到期自动恢复，本人仍在则再次静默暂停。侧脸、背影或识别模型不可用时按陌生人正常告警。`/auto` 可立即结束暂停。
8. 若人物模型缺失或推理失败，系统采用安全优先策略发送 GIF，避免因识别故障漏掉真实人员。
9. 光线和移动分别计算自适应告警间隔，因此开灯文字不会压制紧随其后的人物动态画面。
10. 告警退避只对发出的通知计数：`notify_no_person: false` 时，未识别到人的检查不发消息，也不消耗退避额度，阳光或阴影触发的移动不会挡住随后真人的检查。
11. 画面全黑时判定为房间黑暗：摄像头保持打开，不重开，以黑画面为基准等待开灯（开灯即发提醒）；采样间隔从 `poll_interval_sec` 起每 5 分钟加倍，最长 4 秒，一旦有光立即恢复。
12. 所有触发帧仍保存为 `logs/alert_YYYYMMDD_HHMMSS.jpg`；`alert_*.jpg` 和 `person_*.jpg` 超过 7 天后自动清除，黑帧不会进入检测和告警。
13. 命令监听线程通过 `getUpdates` 长轮询接收手机命令，只接受配置的私人 `chat_id`。
14. 网络超时、Telegram 限流或服务端错误会指数退避重试；配置或鉴权错误直接记录日志。

## 系统托盘

| 菜单 | 作用 |
|---|---|
| `Pause/Resume Monitoring` | 手动暂停或恢复检测；手动暂停不会被调度器自动取消 |
| `[Debug] Open/Close Video Preview` | 打开或关闭实时调试画面 |
| `Select Camera` | 切换摄像头并保存选择 |
| `Telegram Setup` | 创建并打开凭据文件和设置指南 |
| `Send Telegram Test Alert` | 生成测试图片并验证 Telegram |
| `Open Logs` | 打开日志和告警抓拍目录 |
| `Quit` | 关闭预览、调度器、检测器和摄像头 |

托盘颜色：绿色表示监控中，蓝色表示挂起，红色表示摄像头错误。调试预览获得焦点时可用 `Q` 关闭，`C`/`N` 切换下一台摄像头，`P` 切换上一台摄像头。

## 日志和排错

日志写入 `logs/smartcam.log`，每天午夜轮换并保留 7 份。`logs/` 不进入 Git。

告警触发帧保存在 `logs/alert_*.jpg`，识别到人时另存带绿色人物框的 `logs/person_*.jpg`；两类自动证据图片默认保留 7 天，程序启动时及运行中每 6 小时清理一次。`/photo`、`/clip` 及发送用 GIF 是临时文件，完成后自动删除。历史画面分析、镜头摆位和阈值调校见 [检测准确度指南](doc/Detection_Accuracy.md)。

- 没有托盘图标：查看任务栏隐藏图标区域，并检查 `logs/smartcam.log`。
- 找不到摄像头：关闭占用摄像头的软件，确认 Windows 摄像头权限后重启。
- 黑画面不会触发摄像头重开：关灯后摄像头保持打开，以暗画面为基准检测开灯；持续全黑时采样间隔逐步加长到 4 秒，有光立即恢复。连续读取失败 5 次后至少等待 30 秒再恢复摄像头，恢复后托盘自动转回正常。按需拍照先预热，若始终为黑画面则返回暗室画面；可用托盘预览检查镜头遮挡和隐私设置。
- 正常监控保持摄像头打开，`poll_interval_sec` 是读取间隔，不是开关摄像头的间隔。时段外、手动暂停或主人暂停会停止检测，此时无法检测开灯。
- Telegram 没有收到图片：先向机器人发送 `/start`，再运行测试通知。
- 日志出现 `Unauthorized`：在 BotFather 重新生成 Token 并更新凭据文件。
- 日志出现 `chat not found`：清空 `chat_id`，重新发送 `/start` 后再测试。
- 日志出现 `Conflict` 或 HTTP 409：确认同一个 Bot 没有在另一台电脑或另一份程序中同时接收命令。
- 网络超时：确认电脑可以访问 `https://api.telegram.org`。
- 误报过多：提高 `pixel_threshold` 或 `contour_min_area`。
- 漏报：降低上述两个阈值，但需观察噪声和光线变化。

## 测试

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

在已配置真实 Telegram 凭据时，可运行：

```powershell
.\venv\Scripts\python.exe tests\send_telegram_test.py
```

该命令会向配置的私人聊天发送一张生成的蓝色测试图片。

## 项目结构

```text
find-big-wolf2/
├── core/                       摄像头、检测器、动态画面和命令控制
├── models/                     本地 NanoDet / YuNet / SFace 模型及第三方许可证
├── owner_faces/                本人参考照片（Git 忽略）
├── notify/telegram.py          Telegram Bot API 消息与媒体发送
├── notify/telegram_commands.py Telegram 命令长轮询和访问控制
├── ui/                         系统托盘和调试预览
├── utils/                      配置与日志
├── tests/                      Telegram 单元测试和端到端测试脚本
├── doc/                        设置指南与产品需求文档
├── config.example.yaml         可提交的配置模板
├── config.yaml                 当前公开配置（Git 跟踪）
├── config.local.yaml           本机覆盖配置（Git 忽略，可选）
├── telegram_credentials.yaml   私密凭据（Git 忽略）
├── requirements.txt
├── run.bat                     后台启动（托盘）
├── install_autostart.bat       启用开机自动启动
├── uninstall_autostart.bat     取消开机自动启动
└── main.py
```

更详细的产品和工程约束见 [PRD v1.2](doc/SmartCam_Watcher_PRD_v1.2.md)。

## 当前限制

- 仅针对 Windows 和 DirectShow 摄像头验证。
- Telegram Bot 私聊属于 Telegram 云端聊天，不是端到端加密。
- 告警图片会保留在本机 `logs/`；需要自行制定清理或归档策略。
- 摄像头在运行中连续读取失败 5 次会进入错误状态（托盘变红），每 30 秒自动重试打开，恢复后自动转回监控状态。
- `getUpdates` 长轮询要求同一个 Bot 同时只能由这一份 SmartCam 程序接收更新。
- 项目目前以源码和虚拟环境运行，尚未提供正式安装包或 Windows 服务。
