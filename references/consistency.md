# 四向一致性与特效工作流

目标是让四个方向在**同一拍做同一件事**，而不是让四张轮廓相同。以角色右手为例：正面它在画面左侧，背面在画面右侧；右向时是近手，左向时是远手。参考、动作、特效都按这个定义写。

## 1　渲染前：先对参考，不花 GPU 时间

在仓库根目录执行，Python 3.9+，先 `python3 -m pip install -r requirements.txt`。以下用内置人偶预演；正式项目把 `templates/mannequin` 换成自己的 `views` 文件夹，分镜也换成角色自己的副本。

```bash
mkdir -p sprite-project/beats
cp templates/beats/orbit.storyboard.json sprite-project/beats/orbit.json
BOARD=sprite-project/beats/orbit.json
RUN=sprite-project/frames/orbit
python3 scripts/storyboard.py check "$BOARD"
python3 scripts/generate.py --views templates/mannequin --storyboard "$BOARD" --out "$RUN" --dry
python3 scripts/review.py "$RUN" --refs-only
```

检查 `review_refs.png`。新建分镜默认四向独立渲染，比原版三向多一次 H3 调用。旧分镜显式 `views` 仍有效；需要补第四向就在 `views` 加 `"left": {}`，并准备真正的 `left.png`。缺图会报错，不再拿 `right.png` 直接冒充。只在造型、动作和特效均可镜像时，才考虑手动减少机位。切勿把 `mirror.py` 输出覆盖真实左向。

`subject` 只写共用的比例、材质、色块和身份特征；把胸前图案、背部结构等放进对应 `views.<方向>.anchor`。`beats[].motion` 用角色自身左/右和支撑脚，`beats[].see` 才写近侧、远侧和遮挡。正背色彩差异的审计是启发式判断；同色角色误报时，人工确认后可显式 `--no-facing-check`。

### 可选：用 GPT-6.3 Astra 看图并起草外观描述

`review.py` **默认只在本机拼图**。只有加 `--openai` 才调用付费 Responses API。先在自己的终端配置 `OPENAI_API_KEY`，不要把密钥放进分镜、聊天或仓库。发送的是对照图和角色、机位、动作、节拍、约束、特效等分镜字段，不是整段视频。请求设置 `store: false`。使用前确认素材可上传；不想上传就用本地模式。模型可用 `--model` 指定，要求支持图片输入和严格 JSON Schema。

```bash
python3 scripts/review.py "$RUN" --refs-only --openai --draft sprite-project/beats/orbit-identity.json
```

先检查 `review_refs.json` 和候选分镜。`--draft` 只写新文件，保留动作、帧数、种子、特效和节拍，重写 `subject` 及每方向 `anchor`，清除旧渲染记录。确认合适后才把 `BOARD` 改成新路径。不会自动重绘、修图或提交渲染。**不要拿人偶的外观草稿套正式角色。**

## 2　渲染后：对照同一拍

```bash
python3 scripts/generate.py --health
# 需要已配置好的本地 ComfyUI + H3 和 H3_COMFY_INPUT。已有帧的目录不可复用。
python3 scripts/generate.py --views templates/mannequin --storyboard "$BOARD" --out "$RUN"
python3 scripts/review.py "$RUN"
python3 scripts/manifest.py "$RUN" --dirs front,back,left,right
python3 scripts/serve.py --root sprite-project --frames frames/orbit --cmp 1x4 --open
```

- 循环可选 `--lock-loop`，把同一参考接入 H3 的尾帧条件。只在本机节点支持 `last_frame` 且开场图本身适合作为首尾姿势时启用。它不是关节约束。
- `qc.json` 记录各方向结果。缺帧、数量不对、空帧、明显裁切等失败会返回非零退出码。先看失败原因，只有裁切才优先减小 `coverage`。不要混用不同批次的输出目录。
- 调色板漂移比较各方向自己的参考（平滑颜色直方图，总变差 > 0.40 标记），避免把背部色块和正面不同误判成换装。运动量曲线提示可能的跨向时间偏移；循环首尾突变也会提示。这些只给出复查线索，不能确认左右手、细小饰品或精确关节，也不自动拉伸时间轴。
- `review_raw.png` 每行一个方向，每列同一时刻；包含分镜节拍和中间采样。加 `--openai` 可生成分方向、帧号、证据、修正建议的 `review_raw.json`。帧号从 1 开始，0 是参考图。漏采的帧仍需检查。自定义 `--staged-dir` 或 `--no-prep` 时给 `review.py` 传 `--refs`。
- Studio 从 `?frames=` 的根 `manifest.json` 读取键色和时间基准。走跑选「步态周期」，单次施法选「全片时间」保留首尾，待机或环绕选「全片循环」避免重复终点。手动切换不会丢掉已选帧，点「依次填满」才重铺。仅拖入视频时请手动选。最终按相同动作节点选相同槽数，不能只看列数相同。

## 3　特效：单独计算轨迹，最后合成

用 `templates/beats/orbit.storyboard.json` 看完整例子。视频只生成主体，避免在动作句中再次让模型绘制光球、拖尾。Studio 用「底部中心」锚点，预留边距（人高 96 时环绕示例建议 48），导出同一版 PNG 与 Atlas。`origin` 和 `bodyHeight` 是按方向记录的单元格局部脚底锚点和身高估计，单位为导出像素；大幅变形或长饰品时可校正这两个值。

```bash
python3 scripts/spatial_fx.py sprite-project/out/orbit_sheet.png sprite-project/out/orbit_atlas.json \
  "$BOARD" --out sprite-project/out/orbit-fx
python3 scripts/review.py "$RUN" --sheet sprite-project/out/orbit-fx/combined.png \
  --atlas sprite-project/out/orbit-fx/combined_atlas.json
```

合成命令只写**新目录**。可直接使用 `combined.png` 和 `combined_atlas.json`，也可在引擎里按 `behind.png → 原角色图 → above.png` 分层绘制。不要把两张特效层再叠到合成图上。用同一套 Atlas 矩形，支持换行和格间距。方向、槽数、时长不同或特效越界会拒绝导出。`review_atlas.png` 按最终槽位编号，原始帧号不再适用。

```json
"effects": [{
  "color": "#42E5F9", "radius": 0.04, "trail": 0.10,
  "path": [[0.25,0.18,0.10,0.55], [0.50,0.18,0.30,0.60], [0.85,0.18,0.65,0.60]],
  "pins": {"front": [[0.25,50,49], [0.50,52,44]]}
}]
```

- `path` 每项是 `[进度, 角色右, 角色前, 向上]`，后三项以身高为单位，原点为脚底中心。`radius` 同单位，`trail` 是拖尾占全片时长的比例。轨迹按最终槽位采样：单次动作 `i/(N-1)`，循环 `i/N`，`i` 从 0 开始。要无缝环绕，请使进度 0 和 1 的空间位置相同。
- `pins` 可省。要贴手，测量导出图上该方向的手心，写 `[进度, 单元格内 x, 单元格内 y]`，坐标从左上角开始、以导出像素计。上例数字只作格式示意。系统在标记之间插值投影误差，最后一个标记后保持偏移继续飞行，避免释放时跳位。重选帧或改变缩放、边距后要重新量。没有自动识别关节。
- 当前是正交投影、点状粒子与渐暗拖尾，按相对角色中心的深度分前后层。能处理绕身遮挡，不能精确模拟手指与躯干之间的穿插、透视或烟雾流体。附着与遮挡不准时检查 `pins`、方向及深度，不要重抽整段视频。

离线回归：`python3 -m unittest discover -s tests -v`。浏览器存档测试见 `studio/test/archive.e2e.js`。测试不能替代真实 H3 样片验收。
