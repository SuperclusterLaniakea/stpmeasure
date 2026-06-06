#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
STEP 批量测量工具：计算多个 STEP 文件的表面积、体积、轴对齐包围盒长宽高
依赖：pythonocc-core, tkinter（Python 标准库内置）
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import threading
import queue
import logging
import logging.handlers   # 需要 QueueHandler
import pathlib
import csv
import os
import sys
import subprocess
import traceback

# ---------- OCC 导入尝试 ----------
try:
    from OCC.Core.STEPControl import STEPControl_Reader
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.GProp import GProp_GProps
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.TopoDS import TopoDS_Shape
    OCC_AVAILABLE = True
except ImportError:
    OCC_AVAILABLE = False

# ---------- 自定义异常 ----------
class StepReadError(Exception):
    """STEP 文件读取失败"""
    pass

class GeometryError(Exception):
    """几何属性计算错误"""
    pass

# ---------- 几何分析器 ----------
class StepModelAnalyzer:
    """
    封装单个 STEP 文件的分析逻辑。
    负责读取文件、计算表面积、体积、包围盒尺寸。
    """

    def __init__(self, filepath: str):
        if not OCC_AVAILABLE:
            raise RuntimeError("pythonocc-core 未安装，无法创建分析器")
        self.filepath = filepath
        self._shape = None          # 存储 TopoDS_Shape 对象
        self._read_step()           # 构造时立即读取

    def _read_step(self):
        """读取 STEP 文件并获取根形状"""
        reader = STEPControl_Reader()
        status = reader.ReadFile(str(self.filepath))
        # 状态码 1 表示 IFSelect_RetDone，即读取成功
        if status != 1:
            raise StepReadError(f"无法读取文件: {self.filepath}")
        reader.TransferRoots()
        self._shape = reader.OneShape()
        if self._shape.IsNull():
            raise StepReadError(f"文件中无有效几何: {self.filepath}")

    @property
    def filename(self) -> str:
        """返回不含路径的文件名"""
        return pathlib.Path(self.filepath).name

    def surface_area(self) -> float:
        """
        计算表面积（单位：平方毫米，取决于 STEP 文件单位）
        返回浮点数，若形状非法或计算错误则抛出异常
        """
        if self._shape.IsNull():
            raise GeometryError("形状为空")
        props = GProp_GProps()
        brepgprop.SurfaceProperties(self._shape, props)
        area = props.Mass()     # Mass() 返回表面积值
        if area < 0:
            raise GeometryError("表面积计算异常（负值）")
        return area

    def volume(self) -> float:
        """
        计算体积（单位：立方毫米）
        非实体或计算异常则返回 0.0
        """
        if self._shape.IsNull():
            raise GeometryError("形状为空")
        props = GProp_GProps()
        try:
            brepgprop.VolumeProperties(self._shape, props)
            vol = props.Mass()
        except Exception:
            vol = 0.0        # 非实体（如片体）会抛出异常
        if vol < 0:
            vol = 0.0
        return vol

    def bounding_box_dimensions(self) -> dict:
        """
        计算轴对齐包围盒的长、宽、高（单位：毫米）
        返回字典，键为 length, width, height，按降序排列（长 ≥ 宽 ≥ 高）
        """
        if self._shape.IsNull():
            return {"length": 0.0, "width": 0.0, "height": 0.0}
        bbox = Bnd_Box()
        brepbndlib.Add(self._shape, bbox)
        if bbox.IsVoid():
            return {"length": 0.0, "width": 0.0, "height": 0.0}
        xmin, ymin, zmin, xmax, ymax, zmax = bbox.Get()
        spans = [xmax - xmin, ymax - ymin, zmax - zmin]
        spans.sort(reverse=True)
        return {"length": spans[0], "width": spans[1], "height": spans[2]}

# ---------- 单文件处理 ----------
def process_one_file(filepath: str) -> dict:
    """
    处理单个 STEP 文件，返回标准化的结果字典。
    包含字段：filename, surface_area_mm2, volume_mm3,
             length_mm, width_mm, height_mm, error
    若成功，error 为 None；失败则填充错误信息，其余数值为 None 或 0。
    """
    result = {
        "filename": pathlib.Path(filepath).name,
        "surface_area_mm2": None,
        "volume_mm3": None,
        "length_mm": None,
        "width_mm": None,
        "height_mm": None,
        "error": None
    }
    try:
        analyzer = StepModelAnalyzer(str(filepath))
        # 计算结果并四舍五入保留三位小数
        result["surface_area_mm2"] = round(analyzer.surface_area(), 3)
        vol = analyzer.volume()
        result["volume_mm3"] = round(vol, 3)
        dims = analyzer.bounding_box_dimensions()
        result["length_mm"] = round(dims["length"], 3)
        result["width_mm"] = round(dims["width"], 3)
        result["height_mm"] = round(dims["height"], 3)
        # 若体积为0，注明可能为非实体
        if vol == 0.0:
            result["error"] = "非实体，体积为零"
    except Exception as e:
        result["error"] = str(e)
    return result

# ---------- GUI 应用程序 ----------
class StepAnalyzerApp(tk.Tk):
    """主窗口类，包含界面构建、后台线程管理、日志和进度更新"""

    def __init__(self):
        super().__init__()
        self.title("STEP 批量测量工具")
        self.geometry("900x650")
        self.resizable(True, True)

        # 线程控制
        self.stop_event = threading.Event()     # 用于通知工作线程停止
        self.worker_thread = None               # 后台处理线程
        self.log_queue = queue.Queue()          # 日志队列（传递 LogRecord）

        # 日志系统初始化（控制台 + GUI 队列）
        self._setup_logging()

        # 构建界面
        self._build_gui()

        # 定时轮询日志队列和进度队列（100ms 间隔）
        self.after(100, self._poll_log_queue)

        # 检查 OCC 依赖，若缺失则禁用界面
        if not OCC_AVAILABLE:
            messagebox.showerror("依赖缺失", "未安装 pythonocc-core，请执行: pip install pythonocc-core")
            self._set_ui_state("disabled")
        else:
            self._set_ui_state("normal")

    # ---------- 日志设置 ----------
    def _setup_logging(self):
        """
        配置日志系统：
        - 控制台 handler（输出到标准输出）
        - 队列 handler（将 LogRecord 放入 self.log_queue，供 GUI 显示）
        所有 handler 使用相同的格式。
        """
        logger = logging.getLogger()
        logger.setLevel(logging.INFO)
        # 清除已有的 handlers，避免重复添加
        logger.handlers.clear()

        # 统一的日志格式
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s", datefmt="%H:%M:%S")

        # 控制台 handler
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(formatter)
        logger.addHandler(console)

        # 队列 handler，将记录发送到 log_queue
        queue_handler = logging.handlers.QueueHandler(self.log_queue)
        queue_handler.setLevel(logging.INFO)
        queue_handler.setFormatter(formatter)
        logger.addHandler(queue_handler)

    # ---------- 构建界面 ----------
    def _build_gui(self):
        """创建所有 GUI 控件并布局"""
        # 顶部：文件设置区域
        config_frame = ttk.LabelFrame(self, text="文件设置", padding=10)
        config_frame.pack(fill=tk.X, padx=10, pady=5)

        # 输入文件夹
        ttk.Label(config_frame, text="输入文件夹:").grid(row=0, column=0, sticky=tk.W, padx=5, pady=5)
        self.input_dir_var = tk.StringVar()
        self.input_entry = ttk.Entry(config_frame, textvariable=self.input_dir_var, width=60)
        self.input_entry.grid(row=0, column=1, padx=5, pady=5)
        ttk.Button(config_frame, text="浏览...", command=self._browse_input_dir).grid(row=0, column=2, padx=5)

        # 输出 CSV 文件
        ttk.Label(config_frame, text="输出 CSV:").grid(row=1, column=0, sticky=tk.W, padx=5, pady=5)
        self.output_csv_var = tk.StringVar(value=str(pathlib.Path.cwd() / "results.csv"))
        self.output_entry = ttk.Entry(config_frame, textvariable=self.output_csv_var, width=60)
        self.output_entry.grid(row=1, column=1, padx=5, pady=5)
        ttk.Button(config_frame, text="浏览...", command=self._browse_output_csv).grid(row=1, column=2, padx=5)

        # 文件匹配模式与递归选项
        ttk.Label(config_frame, text="文件模式:").grid(row=2, column=0, sticky=tk.W, padx=5, pady=5)
        self.pattern_var = tk.StringVar(value="*.stp")
        self.pattern_entry = ttk.Entry(config_frame, textvariable=self.pattern_var, width=20)
        self.pattern_entry.grid(row=2, column=1, sticky=tk.W, padx=5, pady=5)

        self.recursive_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(config_frame, text="递归搜索子文件夹", variable=self.recursive_var).grid(
            row=2, column=1, sticky=tk.E, padx=5)

        # 进度条区域
        progress_frame = ttk.Frame(self)
        progress_frame.pack(fill=tk.X, padx=10, pady=5)
        ttk.Label(progress_frame, text="进度:").pack(side=tk.LEFT)
        self.progress_bar = ttk.Progressbar(progress_frame, orient=tk.HORIZONTAL, length=600, mode='determinate')
        self.progress_bar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        self.progress_label = ttk.Label(progress_frame, text="0/0")
        self.progress_label.pack(side=tk.LEFT, padx=5)

        # 日志显示区域
        log_frame = ttk.LabelFrame(self, text="实时日志", padding=5)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=12, state='normal', wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        # 初始设为只读，使用 _append_log 时临时改为 normal 写入
        self.log_text.configure(state='disabled')

        # 底部按钮栏
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=tk.X, padx=10, pady=5)

        self.start_btn = ttk.Button(btn_frame, text="开始处理", command=self._start_processing)
        self.start_btn.pack(side=tk.LEFT, padx=5)

        self.stop_btn = ttk.Button(btn_frame, text="停止", command=self._stop_processing, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=5)

        self.clear_log_btn = ttk.Button(btn_frame, text="清空日志", command=self._clear_log)
        self.clear_log_btn.pack(side=tk.LEFT, padx=5)

        self.open_folder_btn = ttk.Button(btn_frame, text="打开输出文件夹", command=self._open_output_folder)
        self.open_folder_btn.pack(side=tk.LEFT, padx=5)

        # 状态栏
        self.status_var = tk.StringVar(value="就绪")
        status_bar = ttk.Label(self, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W)
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)

    # ---------- UI 交互方法 ----------
    def _browse_input_dir(self):
        """浏览选择输入文件夹"""
        path = filedialog.askdirectory(title="选择包含 STEP 文件的文件夹")
        if path:
            self.input_dir_var.set(path)

    def _browse_output_csv(self):
        """浏览选择输出 CSV 文件路径（保存对话框）"""
        path = filedialog.asksaveasfilename(
            title="保存结果为 CSV",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")]
        )
        if path:
            self.output_csv_var.set(path)

    def _set_ui_state(self, state: str):
        """
        根据依赖可用性启用或禁用界面控件。
        注意：此处实现较为简单，只改变开始按钮状态；
        可根据需要扩展控制所有输入控件。
        """
        if state == "disabled":
            self.start_btn.configure(state=tk.DISABLED)
        else:
            self.start_btn.configure(state=tk.NORMAL)

    def _clear_log(self):
        """清空日志文本框"""
        self.log_text.configure(state='normal')
        self.log_text.delete(1.0, tk.END)
        self.log_text.configure(state='disabled')

    def _open_output_folder(self):
        """在系统资源管理器中打开输出 CSV 所在文件夹"""
        csv_path = self.output_csv_var.get().strip()
        if csv_path:
            folder = os.path.dirname(os.path.abspath(csv_path))
            if os.path.exists(folder):
                # 根据操作系统执行不同的打开命令
                if sys.platform.startswith("win"):
                    os.startfile(folder)
                elif sys.platform.startswith("darwin"):
                    subprocess.Popen(["open", folder])
                else:
                    subprocess.Popen(["xdg-open", folder])
            else:
                messagebox.showwarning("路径不存在", "输出文件夹不存在，请先运行处理")

    # ---------- 处理控制 ----------
    def _start_processing(self):
        """
        启动批量处理：
        1. 验证用户输入
        2. 收集文件列表
        3. 初始化进度、状态
        4. 创建工作线程，传入文件列表和输出路径
        """
        input_dir = self.input_dir_var.get().strip()
        if not input_dir or not os.path.isdir(input_dir):
            messagebox.showerror("输入错误", "请输入有效的输入文件夹路径")
            return

        output_csv = self.output_csv_var.get().strip()
        if not output_csv:
            messagebox.showerror("输入错误", "请指定输出 CSV 文件路径")
            return

        pattern = self.pattern_var.get().strip() or "*.stp"
        recursive = self.recursive_var.get()

        # 使用 pathlib 收集文件
        root_path = pathlib.Path(input_dir)
        if recursive:
            files = list(root_path.rglob(pattern))
        else:
            files = list(root_path.glob(pattern))

        if not files:
            messagebox.showinfo("无文件", f"在指定文件夹中未找到匹配 '{pattern}' 的文件")
            return

        # 重置停止事件，确保新的处理可以开始
        self.stop_event.clear()

        # 创建进度队列，用于工作线程向主线程报告进度
        self.progress_queue = queue.Queue()

        # 初始化进度条和状态
        self.progress_bar["maximum"] = len(files)
        self.progress_bar["value"] = 0
        self.progress_label.config(text=f"0/{len(files)}")
        self.start_btn.configure(state=tk.DISABLED)
        self.stop_btn.configure(state=tk.NORMAL)
        self.status_var.set("正在处理...")
        self._clear_log()  # 清空上次日志

        # 创建工作线程，传入文件列表和输出路径
        self.worker_thread = threading.Thread(
            target=self._processing_worker_with_progress,
            args=(files, output_csv),
            daemon=True   # 主线程退出时该线程自动结束
        )
        self.worker_thread.start()

    def _stop_processing(self):
        """设置停止事件，通知工作线程停止"""
        if self.worker_thread and self.worker_thread.is_alive():
            self.stop_event.set()
            self.status_var.set("正在停止...")
            self.stop_btn.configure(state=tk.DISABLED)

    # ---------- 后台工作线程 ----------
    def _processing_worker_with_progress(self, files, output_csv):
        """
        实际处理逻辑（运行在后台线程）：
        - 遍历文件列表，每个文件调用 process_one_file
        - 通过日志记录状态（自动进入日志队列）
        - 通过 progress_queue 发送当前进度索引
        - 全部完成后尝试写入 CSV，并发送完成信号 "DONE"
        """
        logger = logging.getLogger()
        results = []
        total = len(files)
        success_count = 0
        fail_count = 0

        for idx, fpath in enumerate(files, start=1):
            # 检查是否请求停止
            if self.stop_event.is_set():
                logger.info("用户中止处理")
                break

            logger.info(f"正在处理 ({idx}/{total}): {fpath.name}")
            try:
                res = process_one_file(str(fpath))
                results.append(res)
                if res["error"]:
                    fail_count += 1
                    logger.warning(f"  ⚠ {fpath.name} 完成，但有警告: {res['error']}")
                else:
                    success_count += 1
                    logger.info(f"  ✓ {fpath.name} 面积={res['surface_area_mm2']} mm², "
                                f"体积={res['volume_mm3']} mm³, "
                                f"长宽高=({res['length_mm']},{res['width_mm']},{res['height_mm']}) mm")
            except Exception as e:
                fail_count += 1
                logger.error(f"  ✗ {fpath.name} 处理失败: {e}")
                # 添加一个表示失败的结果条目
                results.append({
                    "filename": fpath.name,
                    "surface_area_mm2": None, "volume_mm3": None,
                    "length_mm": None, "width_mm": None, "height_mm": None,
                    "error": str(e)
                })

            # 向进度队列发送当前完成的文件索引
            self.progress_queue.put(idx)

        # 如果没有中途停止且有结果，则写入 CSV
        if not self.stop_event.is_set() and results:
            try:
                self._write_csv(results, output_csv)
                logger.info(f"结果已写入: {output_csv}")
            except Exception as e:
                logger.error(f"写入 CSV 失败: {e}")

        # 最终统计
        logger.info(f"处理完成：成功 {success_count}，失败/警告 {fail_count}，总计 {len(results)}")

        # 发送完成信号，主线程收到后会恢复 UI 状态
        self.progress_queue.put("DONE")

    def _write_csv(self, results, filepath):
        """
        将结果字典列表写入 CSV 文件。
        使用 utf-8-sig 编码以便 Excel 正确显示中文。
        """
        fieldnames = ["filename", "surface_area_mm2", "volume_mm3",
                      "length_mm", "width_mm", "height_mm", "error"]
        with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(results)

    # ---------- 主线程队列轮询（日志 + 进度） ----------
    def _poll_log_queue(self):
        """
        定时（每 100ms）由主线程调用：
        1. 从 log_queue 取出日志记录并追加到 GUI 日志窗口
        2. 从 progress_queue 取出进度数字或 "DONE" 信号，更新进度条和状态
        """
        # 处理日志队列
        while True:
            try:
                record = self.log_queue.get_nowait()
                if record is None:  # 旧版的结束信号（保留兼容）
                    self._on_processing_finished()
                    continue
                if isinstance(record, logging.LogRecord):
                    msg = record.getMessage()
                    self._append_log(msg)
            except queue.Empty:
                break
            except Exception:
                break

        # 处理进度队列
        if hasattr(self, 'progress_queue'):
            try:
                while True:
                    item = self.progress_queue.get_nowait()
                    if item == "DONE":  # 处理完成
                        self._on_processing_finished()
                    elif isinstance(item, int):
                        # 更新进度条和标签
                        self.progress_bar["value"] = item
                        total = int(self.progress_bar["maximum"])
                        self.progress_label.config(text=f"{item}/{total}")
            except queue.Empty:
                pass

        # 每隔 100 毫秒再次轮询
        self.after(100, self._poll_log_queue)

    def _append_log(self, msg: str):
        """向日志文本框追加一行消息，并自动滚动到底部"""
        self.log_text.configure(state='normal')
        self.log_text.insert(tk.END, msg + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state='disabled')  # 恢复只读

    def _on_processing_finished(self):
        """处理完成或停止后的 UI 恢复操作"""
        self.start_btn.configure(state=tk.NORMAL)
        self.stop_btn.configure(state=tk.DISABLED)
        self.status_var.set("就绪")
        # 清理进度队列引用
        if hasattr(self, 'progress_queue'):
            del self.progress_queue

# ---------- 程序入口 ----------
if __name__ == "__main__":
    app = StepAnalyzerApp()
    app.mainloop()