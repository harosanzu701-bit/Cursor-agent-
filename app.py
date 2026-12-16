import base64
import io
import json
import os
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from mss import mss
from PIL import Image, ImageGrab
from pynput import mouse
import requests

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".ai_screen_tutor_config.json")

DEFAULT_CONFIG = {
    "language": "Hinglish",
    "speed_mode": "Fast",  # "Fast" or "Detailed"
    "provider": "Gemini",  # "Gemini", "OpenRouter", "Claude", "Custom"
    "keys": {
        "Gemini": "",
        "OpenRouter": "",
        "Claude": "",
        "Custom": "",
    },
    "models": {
        "Gemini": "gemini-2.5-flash",
        "OpenRouter": "google/gemini-2.5-flash:free",
        "Claude": "claude-3-5-haiku-latest",
        "Custom": "gpt-4o-mini",
    },
    "custom_base_url": "https://api.openai.com/v1/chat/completions",
    "pointer_enabled": True,
    "click_wait_enabled": True,
    "overlay_hidden": False,
}

class RedPointerOverlay:
    """Click-through transparent window showing a red target ring/dot."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)

        self.transparent_color = "#010101"
        self.win.config(bg=self.transparent_color)
        self.win.attributes("-transparentcolor", self.transparent_color)

        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        self.win.geometry(f"{screen_w}x{screen_h}+0+0")

        self.canvas = tk.Canvas(
            self.win,
            width=screen_w,
            height=screen_h,
            bg=self.transparent_color,
            highlightthickness=0,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # Windows click-through style (WS_EX_LAYERED | WS_EX_TRANSPARENT)
        self.win.update_idletasks()
        self._apply_click_through()

        self.target = None  # (x, y)
        self.visible = False

    def _apply_click_through(self):
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id())
            if not hwnd:
                hwnd = self.win.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT
            )
        except Exception:
            pass

    def set_pointer(self, x: int | None, y: int | None, show: bool = True):
        self.canvas.delete("pointer")
        if x is None or y is None or not show:
            self.target = None
            self.visible = False
            return

        self.target = (int(x), int(y))
        self.visible = True
        r_outer = 24
        r_inner = 6

        self.canvas.create_oval(
            x - r_outer,
            y - r_outer,
            x + r_outer,
            y + r_outer,
            outline="#FF2A2A",
            width=4,
            tags="pointer",
        )
        self.canvas.create_oval(
            x - r_inner,
            y - r_inner,
            x + r_inner,
            y + r_inner,
            fill="#FF2A2A",
            outline="#FFFFFF",
            width=2,
            tags="pointer",
        )

    def set_hidden(self, hidden: bool):
        if hidden:
            self.win.withdraw()
        else:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._apply_click_through()

class AITutorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("AI Screen Tutor")
        self.root.attributes("-topmost", True)

        self.cfg = self._load_config()
        self.attached_image: Image.Image | None = None
        self.waiting_for_click = False
        self.last_target: tuple[int, int] | None = None
        self.busy = False

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        # Right side dock panel (left vertical menu + right chat box)
        panel_w = min(430, max(360, int(screen_w * 0.28)))
        panel_h = max(560, screen_h - 48)
        x_pos = max(0, screen_w - panel_w - 8)
        y_pos = 8
        self.root.geometry(f"{panel_w}x{panel_h}+{x_pos}+{y_pos}")
        self.root.configure(bg="#14171F")

        self.overlay = RedPointerOverlay(self.root)
        self.overlay.set_hidden(self.cfg.get("overlay_hidden", False))

        self._build_ui()
        self._start_mouse_listener()
        self._append_system_msg(
            "Ready! Hinglish/English toggle, Multi-API keys, Fast mode, aur Red Pointer active hai."
            if self.cfg["language"] == "Hinglish"
            else "Ready! Hinglish/English toggle, Multi-API keys, Fast mode, and Red Pointer active."
        )

    def _load_config(self) -> dict:
        data = json.loads(json.dumps(DEFAULT_CONFIG))
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                for k, v in saved.items():
                    if isinstance(v, dict) and isinstance(data.get(k), dict):
                        data[k].update(v)
                    else:
                        data[k] = v
            except Exception:
                pass
        return data

    def _save_config(self):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except Exception:
            pass

    def _build_ui(self):
        # Left vertical options bar (top to bottom)
        self.left_bar = tk.Frame(self.root, bg="#1B202C", width=124)
        self.left_bar.pack(side=tk.LEFT, fill=tk.Y)
        self.left_bar.pack_propagate(False)

        # Right chat panel
        self.right_panel = tk.Frame(self.root, bg="#14171F")
        self.right_panel.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        self.btn_lang = self._make_side_btn(self.left_bar, "", self._toggle_language)
        self.btn_speed = self._make_side_btn(self.left_bar, "", self._toggle_speed)
        self.btn_api = self._make_side_btn(self.left_bar, "API Keys", self._open_api_dialog)
        self.btn_pointer = self._make_side_btn(self.left_bar, "", self._toggle_pointer)
        self.btn_click_wait = self._make_side_btn(self.left_bar, "", self._toggle_click_wait)
        self.btn_capture = self._make_side_btn(self.left_bar, "Snap Screen", self._on_snap_screen)
        self.btn_attach = self._make_side_btn(self.left_bar, "Add Photo", self._on_attach_photo)
        self.btn_hide_ov = self._make_side_btn(self.left_bar, "", self._toggle_overlay_hide)
        self.btn_clear = self._make_side_btn(self.left_bar, "Clear Chat", self._clear_chat)

        self._refresh_button_labels()

        # Status bar at top of right panel
        top_strip = tk.Frame(self.right_panel, bg="#1A1E29", padx=8, pady=6)
        top_strip.pack(fill=tk.X)
        self.status_var = tk.StringVar(value="Idle")
        tk.Label(
            top_strip,
            textvariable=self.status_var,
            bg="#1A1E29",
            fg="#8BE9FD",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Chat history box
        chat_frame = tk.Frame(self.right_panel, bg="#14171F", padx=6, pady=6)
        chat_frame.pack(fill=tk.BOTH, expand=True)

        scrollbar = tk.Scrollbar(chat_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.chat_text = tk.Text(
            chat_frame,
            wrap=tk.WORD,
            bg="#0F1218",
            fg="#E6EDF3",
            insertbackground="#FFFFFF",
            font=("Segoe UI", 10),
            relief=tk.FLAT,
            padx=8,
            pady=8,
            yscrollcommand=scrollbar.set,
            state=tk.DISABLED,
        )
        self.chat_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.chat_text.yview)

        self.chat_text.tag_configure("user", foreground="#79C0FF", font=("Segoe UI", 10, "bold"))
        self.chat_text.tag_configure("ai", foreground="#A5F3FC", font=("Segoe UI", 10))
        self.chat_text.tag_configure("sys", foreground="#FBBF24", font=("Segoe UI", 9, "italic"))

        # Attached photo indicator
        self.photo_label_var = tk.StringVar(value="")
        self.photo_label = tk.Label(
            self.right_panel,
            textvariable=self.photo_label_var,
            bg="#14171F",
            fg="#34D399",
            font=("Segoe UI", 8),
            anchor="w",
            padx=8,
        )
        self.photo_label.pack(fill=tk.X)

        # Prompt input + Send button
        input_box = tk.Frame(self.right_panel, bg="#1A1E29", padx=6, pady=6)
        input_box.pack(fill=tk.X, side=tk.BOTTOM)

        self.prompt_entry = tk.Text(
            input_box,
            height=3,
            wrap=tk.WORD,
            bg="#0F1218",
            fg="#FFFFFF",
            insertbackground="#FFFFFF",
            font=("Segoe UI", 10),
            relief=tk.FLAT,
            padx=6,
            pady=4,
        )
        self.prompt_entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))
        self.prompt_entry.bind("<Return>", self._on_enter_send)

        self.send_btn = tk.Button(
            input_box,
            text="Send",
            command=self._on_send_clicked,
            bg="#2563EB",
            fg="#FFFFFF",
            activebackground="#1D4ED8",
            activeforeground="#FFFFFF",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            width=7,
            cursor="hand2",
        )
        self.send_btn.pack(side=tk.RIGHT, fill=tk.Y)

    def _make_side_btn(self, parent, text: str, cmd) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg="#242B3B",
            fg="#F3F4F6",
            activebackground="#334155",
            activeforeground="#FFFFFF",
            relief=tk.FLAT,
            font=("Segoe UI", 8, "bold"),
            pady=7,
            padx=4,
            wraplength=110,
            cursor="hand2",
        )
        btn.pack(fill=tk.X, padx=6, pady=(6, 0))
        return btn

    def _refresh_button_labels(self):
        lang = self.cfg["language"]
        speed = self.cfg["speed_mode"]
        ptr = "ON" if self.cfg["pointer_enabled"] else "OFF"
        wait = "ON" if self.cfg["click_wait_enabled"] else "OFF"
        ov_state = "Show Ovly" if self.cfg["overlay_hidden"] else "Hide Ovly"

        self.btn_lang.config(text=f"Lang: {lang}")
        self.btn_speed.config(text=f"Speed: {speed}")
        self.btn_pointer.config(text=f"Pointer: {ptr}")
        self.btn_click_wait.config(text=f"WaitClick: {wait}")
        self.btn_hide_ov.config(text=ov_state)

    def _set_status(self, msg: str):
        self.root.after(0, lambda: self.status_var.set(msg))

    def _append_msg(self, sender: str, text: str, tag: str):
        def _write():
            self.chat_text.config(state=tk.NORMAL)
            self.chat_text.insert(tk.END, f"{sender}: {text}\n\n", tag)
            self.chat_text.see(tk.END)
            self.chat_text.config(state=tk.DISABLED)

        self.root.after(0, _write)

    def _append_system_msg(self, text: str):
        self._append_msg("System", text, "sys")

    def _toggle_language(self):
        self.cfg["language"] = "English" if self.cfg["language"] == "Hinglish" else "Hinglish"
        self._save_config()
        self._refresh_button_labels()
        self._append_system_msg(f"Language set to {self.cfg['language']}")

    def _toggle_speed(self):
        self.cfg["speed_mode"] = "Detailed" if self.cfg["speed_mode"] == "Fast" else "Fast"
        self._save_config()
        self._refresh_button_labels()
        self._append_system_msg(f"Speed mode: {self.cfg['speed_mode']}")

    def _toggle_pointer(self):
        self.cfg["pointer_enabled"] = not self.cfg["pointer_enabled"]
        self._save_config()
        self._refresh_button_labels()
        if not self.cfg["pointer_enabled"]:
            self.overlay.set_pointer(None, None, show=False)
        elif self.last_target:
            self.overlay.set_pointer(self.last_target[0], self.last_target[1], show=True)

    def _toggle_click_wait(self):
        self.cfg["click_wait_enabled"] = not self.cfg["click_wait_enabled"]
        self._save_config()
        self._refresh_button_labels()
        if not self.cfg["click_wait_enabled"]:
            self.waiting_for_click = False

    def _toggle_overlay_hide(self):
        self.cfg["overlay_hidden"] = not self.cfg["overlay_hidden"]
        self._save_config()
        self._refresh_button_labels()
        self.overlay.set_hidden(self.cfg["overlay_hidden"])

    def _clear_chat(self):
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.delete("1.0", tk.END)
        self.chat_text.config(state=tk.DISABLED)
        self.attached_image = None
        self.photo_label_var.set("")
        self.waiting_for_click = False
        self.last_target = None
        self.overlay.set_pointer(None, None, show=False)

    def _on_attach_photo(self):
        path = filedialog.askopenfilename(
            title="Select Image",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            img = Image.open(path).convert("RGB")
            self.attached_image = img
            self.photo_label_var.set(f"Photo attached: {os.path.basename(path)}")
        except Exception as e:
            messagebox.showerror("Error", f"Photo open nahi ho saki: {e}")

    def _capture_screen(self) -> Image.Image:
        # Hide own panel briefly so screenshot is clean
        was_visible = self.root.state() != "withdrawn"
        if was_visible:
            self.root.withdraw()
            self.root.update()
        try:
            with mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(monitor)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                return img
        finally:
            if was_visible:
                self.root.deiconify()
                self.root.attributes("-topmost", True)

    def _prepare_image_b64(self, img: Image.Image) -> tuple[str, int, int]:
        fast = self.cfg["speed_mode"] == "Fast"
        max_w = 960 if fast else 1440
        quality = 62 if fast else 82

        w, h = img.size
        if w > max_w:
            ratio = max_w / float(w)
            img = img.resize((max_w, max(1, int(h * ratio))), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        b64_str = base64.b64encode(buf.getvalue()).decode("utf-8")
        return b64_str, img.size[0], img.size[1]

    def _on_snap_screen(self):
        if self.busy:
            return
        user_prompt = self.prompt_entry.get("1.0", tk.END).strip()
        if not user_prompt:
            user_prompt = (
                "Screen dekh kar next step batao aur target option ke coordinates do."
                if self.cfg["language"] == "Hinglish"
                else "Inspect the screen, give the next step, and return target coordinates."
            )
        self.prompt_entry.delete("1.0", tk.END)
        self._append_msg("You", f"[Screen Snap] {user_prompt}", "user")
        threading.Thread(
            target=self._run_vision_turn, args=(user_prompt, True), daemon=True
        ).start()

    def _on_enter_send(self, event):
        if not (event.state & 0x1):  # Shift+Enter allows newline
            self._on_send_clicked()
            return "break"

    def _on_send_clicked(self):
        if self.busy:
            return
        text = self.prompt_entry.get("1.0", tk.END).strip()
        has_img = self.attached_image is not None
        if not text and not has_img:
            return
        if not text:
            text = (
                "Is photo/screen ko dekh kar guide karo."
                if self.cfg["language"] == "Hinglish"
                else "Guide me based on this image/screen."
            )
        self.prompt_entry.delete("1.0", tk.END)
        self._append_msg("You", text, "user")
        threading.Thread(
            target=self._run_vision_turn, args=(text, not has_img), daemon=True
        ).start()

    def _start_mouse_listener(self):
        def on_click(x, y, button, pressed):
            if not pressed or button != mouse.Button.left:
                return
            if not self.cfg.get("click_wait_enabled", True):
                return
            if not self.waiting_for_click or self.last_target is None or self.busy:
                return

            tx, ty = self.last_target
            # Check if user clicked near the red pointer target (within 65px)
            if ((x - tx) ** 2 + (y - ty) ** 2) ** 0.5 <= 65:
                self.waiting_for_click = False
                self.root.after(0, lambda: self.overlay.set_pointer(None, None, show=False))
                next_prompt = (
                    f"User ne target ({tx}, {ty}) ke paas click kar diya. Ab agla step batao."
                    if self.cfg["language"] == "Hinglish"
                    else f"User clicked near target ({tx}, {ty}). Give the next step."
                )
                threading.Thread(
                    target=self._run_vision_turn, args=(next_prompt, True), daemon=True
                ).start()

        listener = mouse.Listener(on_click=on_click)
        listener.daemon = True
        listener.start()

    def _build_system_instruction(self, img_w: int, img_h: int) -> str:
        lang_rule = (
            "Reply in clear, natural Hinglish (Roman Hindi + English UI/game terms)."
            if self.cfg["language"] == "Hinglish"
            else "Reply in clear, concise English."
        )
        speed_rule = (
            "Be ultra-fast and brief: max 1-2 short sentences."
            if self.cfg["speed_mode"] == "Fast"
            else "Give clear step-by-step guidance in 2-4 concise sentences."
        )
        return (
            f"You are an interactive AI Screen Tutor. {lang_rule} {speed_rule} "
            f"The attached image resolution is {img_w}x{img_h} pixels. "
            "If there is a specific UI button/area to click next, include exact pixel coordinates on the image "
            "at the very end in this exact format: TARGET: x, y (for example: TARGET: 420, 310). "
            "If no click target applies, write TARGET: none."
        )

    def _run_vision_turn(self, user_prompt: str, capture_if_no_photo: bool):
        self.busy = True
        self._set_status("Thinking...")
        try:
            img = self.attached_image
            if img is None and capture_if_no_photo:
                img = self._capture_screen()

            # Clear one-time attached photo after use
            if self.attached_image is not None:
                self.attached_image = None
                self.root.after(0, lambda: self.photo_label_var.set(""))

            img_b64 = None
            img_w, img_h = 1280, 720
            if img is not None:
                img_b64, img_w, img_h = self._prepare_image_b64(img)

            provider = self.cfg["provider"]
            api_key = self.cfg["keys"].get(provider, "").strip()
            model = self.cfg["models"].get(provider, "").strip()

            if not api_key:
                self._append_system_msg(f"{provider} API key set nahi hai. Left bar se 'API Keys' dabao.")
                return

            sys_inst = self._build_system_instruction(img_w, img_h)
            reply_text = self._call_provider(provider, api_key, model, sys_inst, user_prompt, img_b64)

            clean_text, coords = self._parse_target(reply_text, img_w, img_h)
            self._append_msg("AI Tutor", clean_text, "ai")

            if coords is not None:
                sx, sy = self._scale_to_screen(coords[0], coords[1], img_w, img_h)
                self.last_target = (sx, sy)
                if self.cfg["pointer_enabled"]:
                    self.root.after(0, lambda: self.overlay.set_pointer(sx, sy, show=True))
                if self.cfg["click_wait_enabled"]:
                    self.waiting_for_click = True
                    self._set_status(f"Red pointer at ({sx}, {sy}) — click to continue")
                else:
                    self._set_status("Ready")
            else:
                self.last_target = None
                self.waiting_for_click = False
                self.root.after(0, lambda: self.overlay.set_pointer(None, None, show=False))
                self._set_status("Ready")

        except Exception as e:
            self._append_system_msg(f"Error: {e}")
            self._set_status("Error")
        finally:
            self.busy = False

    def _scale_to_screen(self, x: int, y: int, img_w: int, img_h: int) -> tuple[int, int]:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        sx = max(0, min(sw - 1, int(x * sw / max(1, img_w))))
        sy = max(0, min(sh - 1, int(y * sh / max(1, img_h))))
        return sx, sy

    def _parse_target(self, text: str, img_w: int, img_h: int) -> tuple[str, tuple[int, int] | None]:
        match = re.search(r"TARGET\s*:\s*(\d+)\s*,\s*(\d+)", text, re.IGNORECASE)
        coords = None
        if match:
            cx = max(0, min(img_w - 1, int(match.group(1))))
            cy = max(0, min(img_h - 1, int(match.group(2))))
            coords = (cx, cy)

        cleaned = re.sub(r"TARGET\s*:\s*(?:\d+\s*,\s*\d+|none)", "", text, flags=re.IGNORECASE).strip()
        return cleaned or text.strip(), coords

    def _call_provider(
        self,
        provider: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        img_b64: str | None,
    ) -> str:
        max_tok = 160 if self.cfg["speed_mode"] == "Fast" else 500

        if provider == "Gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            parts = [{"text": f"{system_prompt}\n\nUser: {user_prompt}"}]
            if img_b64:
                parts.append({"inline_data": {"mime_type": "image/jpeg", "data": img_b64}})
            payload = {
                "contents": [{"parts": parts}],
                "generationConfig": {"maxOutputTokens": max_tok, "temperature": 0.3},
            }
            resp = requests.post(url, json=payload, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]

        if provider == "Claude":
            url = "https://api.anthropic.com/v1/messages"
            content = []
            if img_b64:
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": img_b64,
                        },
                    }
                )
            content.append({"type": "text", "text": user_prompt})
            payload = {
                "model": model,
                "max_tokens": max_tok,
                "system": system_prompt,
                "messages": [{"role": "user", "content": content}],
            }
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            return "".join(block.get("text", "") for block in data.get("content", []))

        # OpenRouter or Custom OpenAI-compatible endpoint
        url = (
            "https://openrouter.ai/api/v1/chat/completions"
            if provider == "OpenRouter"
            else self.cfg.get("custom_base_url", "https://api.openai.com/v1/chat/completions").strip()
        )
        user_content = [{"type": "text", "text": user_prompt}]
        if img_b64:
            user_content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}
            )
        payload = {
            "model": model,
            "max_tokens": max_tok,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if provider == "OpenRouter":
            headers["HTTP-Referer"] = "https://github.com/ai-screen-tutor"
            headers["X-Title"] = "AI Screen Tutor"

        resp = requests.post(url, headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    def _open_api_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("API Keys & Models")
        win.attributes("-topmost", True)
        win.configure(bg="#1B202C")
        win.geometry("360x320")

        tk.Label(win, text="Provider:", bg="#1B202C", fg="#FFFFFF", font=("Segoe UI", 9, "bold")).pack(
            anchor="w", padx=12, pady=(10, 2)
        )
        prov_var = tk.StringVar(value=self.cfg["provider"])
        providers = ["Gemini", "OpenRouter", "Claude", "Custom"]
        tk.OptionMenu(win, prov_var, *providers).pack(fill=tk.X, padx=12)

        tk.Label(win, text="API Key:", bg="#1B202C", fg="#FFFFFF", font=("Segoe UI", 9, "bold")).pack(
            anchor="w", padx=12, pady=(8, 2)
        )
        key_var = tk.StringVar(value=self.cfg["keys"].get(prov_var.get(), ""))
        key_entry = tk.Entry(win, textvariable=key_var, show="*", bg="#0F1218", fg="#FFFFFF")
        key_entry.pack(fill=tk.X, padx=12)

        tk.Label(win, text="Model Name:", bg="#1B202C", fg="#FFFFFF", font=("Segoe UI", 9, "bold")).pack(
            anchor="w", padx=12, pady=(8, 2)
        )
        model_var = tk.StringVar(value=self.cfg["models"].get(prov_var.get(), ""))
        model_entry = tk.Entry(win, textvariable=model_var, bg="#0F1218", fg="#FFFFFF")
        model_entry.pack(fill=tk.X, padx=12)

        tk.Label(
            win, text="Custom Endpoint URL (if Custom):", bg="#1B202C", fg="#9CA3AF", font=("Segoe UI", 8)
        ).pack(anchor="w", padx=12, pady=(8, 2))
        url_var = tk.StringVar(value=self.cfg.get("custom_base_url", ""))
        url_entry = tk.Entry(win, textvariable=url_var, bg="#0F1218", fg="#FFFFFF")
        url_entry.pack(fill=tk.X, padx=12)

        def on_prov_change(*_):
            p = prov_var.get()
            key_var.set(self.cfg["keys"].get(p, ""))
            model_var.set(self.cfg["models"].get(p, ""))

        prov_var.trace_add("write", on_prov_change)

        def save_and_close():
            p = prov_var.get()
            self.cfg["provider"] = p
            self.cfg["keys"][p] = key_var.get().strip()
            self.cfg["models"][p] = model_var.get().strip()
            self.cfg["custom_base_url"] = url_var.get().strip()
            self._save_config()
            self._append_system_msg(f"Saved {p} ({self.cfg['models'][p]})")
            win.destroy()

        tk.Button(
            win,
            text="Save",
            command=save_and_close,
            bg="#2563EB",
            fg="#FFFFFF",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            pady=6,
        ).pack(pady=14, padx=12, fill=tk.X)

def main():
    root = tk.Tk()
    app = AITutorApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()
