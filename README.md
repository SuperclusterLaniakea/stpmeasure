# STEP 批量测量工具

## 简介
一个基于 Python 的桌面 GUI 程序，用于批量读取 STEP 格式的 CAD 模型文件，并自动计算每个零件的 **表面积**、**体积** 以及 **轴对齐包围盒的长、宽、高**。结果可导出为 CSV 文件，方便在 Excel 中进行进一步分析或统计。

程序界面采用 `tkinter` 开发，几何计算内核借助 `pythonocc-core`（OpenCASCADE 的 Python 绑定），保证计算精度与工业级标准一致。

## 原理
1. **STEP 文件解析**  
   使用 `STEPControl_Reader` 读取 `.stp` / `.step` 文件，提取模型根形状（`TopoDS_Shape`）。若文件无法读取或形状为空，则抛出异常并记录错误。

2. **表面积计算**  
   通过 `brepgprop.SurfaceProperties` 获取形状的表面积（`GProp_GProps.Mass()`），结果以平方毫米为单位（单位与 STEP 文件中的长度单位一致，通常为毫米）。

3. **体积计算**  
   调用 `brepgprop.VolumeProperties` 计算实体体积。对于非实体（如片体、线框），该函数会抛出异常，此时体积按 `0.0` 处理，并在结果中标注“非实体，体积为零”。

4. **包围盒尺寸计算**  
   利用 `Bnd_Box` 和 `brepbndlib.Add` 构建模型的轴对齐包围盒，获取 X、Y、Z 方向的跨度。对三个方向尺寸降序排列，依次作为 **长（length）、宽（width）、高（height）**，同样以毫米为单位。

5. **多线程与实时反馈**  
   后台工作线程依次处理文件，通过队列将日志和进度信息发送到主线程，避免界面卡死。支持随时中止处理。

6. **结果保存**  
   所有文件处理完成后，将结果写入 UTF-8 with BOM 编码的 CSV 文件，确保在 Excel 中直接打开时中文注释正常显示。

## 功能特性
- 支持批量处理一个文件夹及其子文件夹内的 STEP 文件（可配置通配符，如 `*.stp`）。
- 实时显示处理进度、成功/失败数量以及详细日志。
- 自动识别非实体模型，体积标记为 `0` 并给出警告。
- 结果包含：文件名、表面积（mm²）、体积（mm³）、长（mm）、宽（mm）、高（mm）、错误信息。
- 可随时停止处理，已计算的结果不会丢失。
- 提供“打开输出文件夹”按钮，快速定位生成的 CSV 文件。
- 错误与异常被捕获并记录在 CSV 的 `error` 字段中，不影响其他文件的处理。

## 环境依赖
- Python 3.6 或更高版本
- [pythonocc-core](https://github.com/tpaviot/pythonocc-core) （7.4.0 及以上版本推荐）
- `tkinter` — Python 标准库内置，通常无需额外安装。

## 安装
1. 克隆或下载本仓库代码。
2. 安装 `pythonocc-core`：
   ```bash
   pip install pythonocc-core
