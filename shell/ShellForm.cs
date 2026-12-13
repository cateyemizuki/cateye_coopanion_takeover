using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace TakeoverShell
{
    internal sealed class ShellForm : Form
    {
        private const int WM_NCCALCSIZE = 0x0083;
        private const int WM_NCLBUTTONDOWN = 0x00A1;
        private const int WM_GETMINMAXINFO = 0x0024;
        private const int WM_ACTIVATE = 0x0006;

        private const int HTCAPTION = 2;
        private const int HTLEFT = 10;
        private const int HTRIGHT = 11;
        private const int HTTOP = 12;
        private const int HTTOPLEFT = 13;
        private const int HTTOPRIGHT = 14;
        private const int HTBOTTOM = 15;
        private const int HTBOTTOMLEFT = 16;
        private const int HTBOTTOMRIGHT = 17;

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWCP_ROUND = 2;

        private readonly LaunchOptions _opts;
        private readonly string _pipeName;
        private readonly WebView2 _webView;
        private readonly CancellationTokenSource _cts = new CancellationTokenSource();
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();
        private readonly string _boundsFile;
        private bool _webReady;
        private bool _darkMode;
        private string _currentBaseOrigin = "";

        [StructLayout(LayoutKind.Sequential)]
        private struct RECT { public int Left, Top, Right, Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        private struct NCCALCSIZE_PARAMS
        {
            public RECT rgrc0, rgrc1, rgrc2;
            public IntPtr lppos;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT { public int X, Y; }

        [StructLayout(LayoutKind.Sequential)]
        private struct MINMAXINFO
        {
            public POINT ptReserved;
            public POINT ptMaxSize;
            public POINT ptMaxPosition;
            public POINT ptMinTrackSize;
            public POINT ptMaxTrackSize;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MARGINS { public int cxLeftWidth, cxRightWidth, cyTopHeight, cyBottomHeight; }

        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern int GetSystemMetrics(int nIndex);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        private const int SW_SHOWNORMAL = 1;

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("dwmapi.dll")]
        private static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd, ref MARGINS pMarInset);

        public ShellForm(LaunchOptions opts, string pipeName)
        {
            _opts = opts;
            _pipeName = pipeName;
            _darkMode = opts.DarkTheme;
            _boundsFile = Path.Combine(opts.DataDir, "shell-window-bounds.json");

            if (Uri.TryCreate(opts.Url, UriKind.Absolute, out var u))
                _currentBaseOrigin = u.GetLeftPart(UriPartial.Authority);

            Text = opts.Title;
            ShowInTaskbar = true;
            StartPosition = FormStartPosition.CenterScreen;
            MinimumSize = new Size(860, 560);
            Size = new Size(1060, 700);
            FormBorderStyle = FormBorderStyle.Sizable;
            DoubleBuffered = true;
            BackColor = _darkMode ? Color.FromArgb(20, 22, 26) : Color.FromArgb(245, 246, 248);

            TryLoadIcon(opts.IconPath);
            TryRestoreBounds();

            _webView = new WebView2
            {
                Dock = DockStyle.Fill,
                DefaultBackgroundColor = BackColor
            };
            Controls.Add(_webView);

            Load += OnFormLoad;
            Resize += (_, __) => SendWindowState();
            Activated += (_, __) => SendWindowState();
            Deactivate += (_, __) => SendWindowState();
            FormClosing += OnFormClosing;
        }

        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                // Keep thickframe, caption, min/max boxes so Windows 11 rounded corners, shadow, and Snap work natively.
                cp.Style |= 0x00040000 | 0x00C00000 | 0x00020000 | 0x00010000 | 0x00080000;
                return cp;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyDwmChrome();
        }

        private void ApplyDwmChrome()
        {
            try
            {
                int pref = DWMWCP_ROUND;
                DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref pref, sizeof(int));
                int dark = _darkMode ? 1 : 0;
                DwmSetWindowAttribute(Handle, DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, sizeof(int));
                var margins = new MARGINS { cxLeftWidth = 0, cxRightWidth = 0, cyTopHeight = 1, cyBottomHeight = 0 };
                DwmExtendFrameIntoClientArea(Handle, ref margins);
            }
            catch
            {
                // Older Windows 10 builds may ignore corner preference.
            }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                if (WindowState == FormWindowState.Maximized)
                {
                    // Trim the invisible resize border overflow when maximized so nothing clips off-screen.
                    var nccsp = Marshal.PtrToStructure<NCCALCSIZE_PARAMS>(m.LParam);
                    int pad = GetSystemMetrics(92 /* SM_CXPADDEDBORDER */);
                    int fx = GetSystemMetrics(32 /* SM_CXSIZEFRAME */) + pad;
                    int fy = GetSystemMetrics(33 /* SM_CYSIZEFRAME */) + pad;
                    nccsp.rgrc0.Left += fx;
                    nccsp.rgrc0.Right -= fx;
                    nccsp.rgrc0.Top += fy;
                    nccsp.rgrc0.Bottom -= fy;
                    Marshal.StructureToPtr(nccsp, m.LParam, false);
                }
                m.Result = IntPtr.Zero;
                return;
            }

            if (m.Msg == WM_GETMINMAXINFO)
            {
                base.WndProc(ref m);
                var mmi = Marshal.PtrToStructure<MINMAXINFO>(m.LParam);
                var screen = Screen.FromHandle(Handle);
                var wa = screen.WorkingArea;
                var sb = screen.Bounds;
                mmi.ptMaxPosition.X = Math.Abs(wa.Left - sb.Left);
                mmi.ptMaxPosition.Y = Math.Abs(wa.Top - sb.Top);
                mmi.ptMaxSize.X = wa.Width;
                mmi.ptMaxSize.Y = wa.Height;
                Marshal.StructureToPtr(mmi, m.LParam, false);
                m.Result = IntPtr.Zero;
                return;
            }

            if (m.Msg == WM_ACTIVATE)
            {
                base.WndProc(ref m);
                SendWindowState();
                return;
            }

            base.WndProc(ref m);
        }

        private async void OnFormLoad(object? sender, EventArgs e)
        {
            // Force visible even when spawned by a windowsHide/SW_HIDE parent process (Coopanion Core).
            ShowWindow(Handle, SW_SHOWNORMAL);
            bool wasTop = TopMost;
            TopMost = true;
            Activate();
            SetForegroundWindow(Handle);
            TopMost = wasTop;

            StartPipeListener();
            StartParentWatcher();

            try
            {
                string userDataDir = Path.Combine(_opts.DataDir, "webview2-profile");
                Directory.CreateDirectory(userDataDir);
                var env = await CoreWebView2Environment.CreateAsync(null, userDataDir);
                await _webView.EnsureCoreWebView2Async(env);

                var core = _webView.CoreWebView2;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = false;
                core.Settings.AreBrowserAcceleratorKeysEnabled = true;

                core.NewWindowRequested += (s, ev) =>
                {
                    ev.Handled = true;
                    if (!string.IsNullOrEmpty(ev.Uri) && (ev.Uri.StartsWith("http://") || ev.Uri.StartsWith("https://")))
                    {
                        try { Process.Start(new ProcessStartInfo(ev.Uri) { UseShellExecute = true }); } catch { }
                    }
                };

                core.NavigationStarting += (s, ev) =>
                {
                    if (Uri.TryCreate(ev.Uri, UriKind.Absolute, out var target) && !target.IsLoopback)
                    {
                        ev.Cancel = true;
                        try { Process.Start(new ProcessStartInfo(ev.Uri) { UseShellExecute = true }); } catch { }
                    }
                };

                core.WebMessageReceived += OnWebMessageReceived;
                core.NavigationCompleted += (_, __) =>
                {
                    _webReady = true;
                    SendWindowState();
                };

                core.Navigate(_opts.Url);
            }
            catch (Exception ex)
            {
                MessageBox.Show("初始化 WebView2 窗口失败：" + ex.Message, _opts.Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            try
            {
                var msg = _json.Deserialize<Dictionary<string, object>>(e.WebMessageAsJson);
                if (msg == null || !msg.TryGetValue("type", out var typeObj)) return;
                string type = Convert.ToString(typeObj) ?? "";

                switch (type)
                {
                    case "minimize":
                        WindowState = FormWindowState.Minimized;
                        break;
                    case "toggleMaximize":
                        WindowState = WindowState == FormWindowState.Maximized
                            ? FormWindowState.Normal
                            : FormWindowState.Maximized;
                        SendWindowState();
                        break;
                    case "close":
                        Close();
                        break;
                    case "startDrag":
                        if (WindowState == FormWindowState.Maximized)
                        {
                            // Native drag-restore when dragging maximized titlebar
                            var cursor = Cursor.Position;
                            double ratio = Width > 0 ? (double)(cursor.X - Left) / Width : 0.5;
                            WindowState = FormWindowState.Normal;
                            Left = cursor.X - (int)(Width * ratio);
                            Top = cursor.Y - 16;
                        }
                        ReleaseCapture();
                        SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
                        break;
                    case "startResize":
                        if (WindowState == FormWindowState.Normal && msg.TryGetValue("edge", out var edgeObj))
                        {
                            int ht = Convert.ToString(edgeObj) switch
                            {
                                "n" => HTTOP,
                                "s" => HTBOTTOM,
                                "w" => HTLEFT,
                                "e" => HTRIGHT,
                                "nw" => HTTOPLEFT,
                                "ne" => HTTOPRIGHT,
                                "sw" => HTBOTTOMLEFT,
                                "se" => HTBOTTOMRIGHT,
                                _ => 0
                            };
                            if (ht != 0)
                            {
                                ReleaseCapture();
                                SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)ht, IntPtr.Zero);
                            }
                        }
                        break;
                    case "setTheme":
                        if (msg.TryGetValue("dark", out var darkObj))
                        {
                            _darkMode = Convert.ToBoolean(darkObj);
                            BackColor = _darkMode ? Color.FromArgb(20, 22, 26) : Color.FromArgb(245, 246, 248);
                            _webView.DefaultBackgroundColor = BackColor;
                            ApplyDwmChrome();
                        }
                        break;
                    case "setTitle":
                        if (msg.TryGetValue("title", out var titleObj))
                        {
                            string t = Convert.ToString(titleObj) ?? "";
                            if (!string.IsNullOrWhiteSpace(t)) Text = t;
                        }
                        break;
                    case "getState":
                        SendWindowState();
                        break;
                }
            }
            catch
            {
                // Ignore malformed messages from page.
            }
        }

        private void SendWindowState()
        {
            if (!_webReady || _webView.CoreWebView2 == null || IsDisposed) return;
            try
            {
                var payload = _json.Serialize(new Dictionary<string, object>
                {
                    ["type"] = "windowState",
                    ["maximized"] = WindowState == FormWindowState.Maximized,
                    ["minimized"] = WindowState == FormWindowState.Minimized,
                    ["active"] = Form.ActiveForm == this
                });
                _webView.CoreWebView2.PostWebMessageAsJson(payload);
            }
            catch { }
        }

        private void StartPipeListener()
        {
            Task.Run(async () =>
            {
                while (!_cts.IsCancellationRequested)
                {
                    try
                    {
                        using var server = new NamedPipeServerStream(_pipeName, PipeDirection.In, 1, PipeTransmissionMode.Byte, PipeOptions.Asynchronous);
                        await server.WaitForConnectionAsync(_cts.Token);
                        using var reader = new StreamReader(server, Encoding.UTF8);
                        string? line = await reader.ReadLineAsync();
                        if (!IsDisposed)
                        {
                            BeginInvoke((Action)(() =>
                            {
                                if (WindowState == FormWindowState.Minimized)
                                    WindowState = FormWindowState.Normal;
                                bool wasTop = TopMost;
                                TopMost = true;
                                Show();
                                Activate();
                                TopMost = wasTop;
                                if (!string.IsNullOrWhiteSpace(line) &&
                                    Uri.TryCreate(line, UriKind.Absolute, out var nextUri) &&
                                    nextUri.IsLoopback)
                                {
                                    string nextOrigin = nextUri.GetLeftPart(UriPartial.Authority);
                                    if (nextOrigin != _currentBaseOrigin)
                                    {
                                        _currentBaseOrigin = nextOrigin;
                                        _webView.CoreWebView2?.Navigate(line);
                                    }
                                    else if (!string.IsNullOrEmpty(nextUri.Fragment) && _webReady)
                                    {
                                        var payload = _json.Serialize(new Dictionary<string, object>
                                        {
                                            ["type"] = "navigateTab",
                                            ["hash"] = nextUri.Fragment
                                        });
                                        _webView.CoreWebView2?.PostWebMessageAsJson(payload);
                                    }
                                }
                            }));
                        }
                    }
                    catch (OperationCanceledException)
                    {
                        break;
                    }
                    catch
                    {
                        await Task.Delay(250);
                    }
                }
            }, _cts.Token);
        }

        private void StartParentWatcher()
        {
            if (_opts.ParentPid <= 0) return;
            Task.Run(async () =>
            {
                try
                {
                    var parent = Process.GetProcessById(_opts.ParentPid);
                    while (!_cts.IsCancellationRequested)
                    {
                        if (parent.HasExited) break;
                        await Task.Delay(1500, _cts.Token);
                    }
                }
                catch
                {
                    // Parent already exited.
                }
                if (!_cts.IsCancellationRequested && !IsDisposed)
                {
                    try { BeginInvoke((Action)(() => Close())); } catch { }
                }
            }, _cts.Token);
        }

        private void OnFormClosing(object? sender, FormClosingEventArgs e)
        {
            SaveBounds();
            _cts.Cancel();
        }

        private void TryLoadIcon(string iconPath)
        {
            try
            {
                if (!string.IsNullOrWhiteSpace(iconPath) && File.Exists(iconPath))
                {
                    Icon = new Icon(iconPath);
                }
            }
            catch { }
        }

        private void TryRestoreBounds()
        {
            try
            {
                if (!File.Exists(_boundsFile)) return;
                var data = _json.Deserialize<Dictionary<string, object>>(File.ReadAllText(_boundsFile, Encoding.UTF8));
                if (data == null) return;
                int x = Convert.ToInt32(data["x"]);
                int y = Convert.ToInt32(data["y"]);
                int w = Math.Max(MinimumSize.Width, Convert.ToInt32(data["w"]));
                int h = Math.Max(MinimumSize.Height, Convert.ToInt32(data["h"]));
                var rect = new Rectangle(x, y, w, h);
                foreach (var s in Screen.AllScreens)
                {
                    if (s.WorkingArea.IntersectsWith(rect))
                    {
                        StartPosition = FormStartPosition.Manual;
                        Bounds = rect;
                        break;
                    }
                }
            }
            catch { }
        }

        private void SaveBounds()
        {
            try
            {
                var r = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                if (r.Width < 400 || r.Height < 300) return;
                Directory.CreateDirectory(Path.GetDirectoryName(_boundsFile)!);
                var payload = _json.Serialize(new Dictionary<string, object>
                {
                    ["x"] = r.X,
                    ["y"] = r.Y,
                    ["w"] = r.Width,
                    ["h"] = r.Height
                });
                File.WriteAllText(_boundsFile, payload, new UTF8Encoding(false));
            }
            catch { }
        }
    }
}
