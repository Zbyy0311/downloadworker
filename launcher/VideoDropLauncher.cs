using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace VideoDropLauncher
{
    static class Program
    {
        private const string MutexName = @"Local\VideoDropLocalLauncherMutex_8000";

        [STAThread]
        static int Main(string[] args)
        {
            bool smokeTest = false;
            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    if (string.Equals(args[i], "--smoke-test", StringComparison.OrdinalIgnoreCase))
                    {
                        smokeTest = true;
                        break;
                    }
                }
            }

            if (smokeTest)
            {
                return RunSmokeTest();
            }

            bool createdNew = false;
            using (Mutex mutex = new Mutex(true, MutexName, out createdNew))
            {
                if (!createdNew)
                {
                    OpenStandaloneWindow(AppDomain.CurrentDomain.BaseDirectory, ServerController.ServiceUrl);
                    return 0;
                }

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new TrayAppContext());
                return 0;
            }
        }

        private static int RunSmokeTest()
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string logsDir = Path.Combine(baseDir, "logs");
            Directory.CreateDirectory(logsDir);
            string smokeOut = Path.Combine(logsDir, "smoke_test.txt");
            string appBrowser = FindAppBrowserPath() ?? "NONE";

            ServerController controller = new ServerController(baseDir);
            try
            {
                string err;
                if (!controller.EnsureEnvironment(out err))
                {
                    File.WriteAllText(smokeOut, "ENV_ERROR: " + err + "\r\n", Encoding.UTF8);
                    return 1;
                }

                if (!controller.StartServer(out err))
                {
                    File.WriteAllText(smokeOut, "START_ERROR: " + err + "\r\n", Encoding.UTF8);
                    return 1;
                }

                if (!controller.WaitForHealth(15000))
                {
                    File.WriteAllText(smokeOut, "HEALTH_TIMEOUT\r\n", Encoding.UTF8);
                    return 1;
                }

                File.WriteAllText(
                    smokeOut,
                    string.Format("SMOKE_TEST_OK\r\nAPP_BROWSER: {0}\r\n", appBrowser),
                    Encoding.UTF8
                );
                return 0;
            }
            catch (Exception ex)
            {
                File.WriteAllText(smokeOut, "EXCEPTION: " + ex.ToString() + "\r\n", Encoding.UTF8);
                return 1;
            }
            finally
            {
                controller.StopServer();
            }
        }

        public static string FindAppBrowserPath()
        {
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string pf86 = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86);
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);

            string[] candidates = new string[]
            {
                Path.Combine(pf, "Google", "Chrome", "Application", "chrome.exe"),
                Path.Combine(pf86, "Google", "Chrome", "Application", "chrome.exe"),
                Path.Combine(localApp, "Google", "Chrome", "Application", "chrome.exe"),
                Path.Combine(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
                Path.Combine(pf, "Microsoft", "Edge", "Application", "msedge.exe")
            };

            for (int i = 0; i < candidates.Length; i++)
            {
                if (!string.IsNullOrEmpty(candidates[i]) && File.Exists(candidates[i]))
                {
                    return candidates[i];
                }
            }
            return null;
        }

        public static void OpenStandaloneWindow(string baseDir, string url)
        {
            string browserPath = FindAppBrowserPath();
            if (string.IsNullOrEmpty(browserPath))
            {
                OpenUrl(url);
                return;
            }

            try
            {
                string profileDir = Path.Combine(baseDir, "logs", "app-profile");
                Directory.CreateDirectory(profileDir);
                string firstRunMarker = Path.Combine(profileDir, "First Run");
                if (!File.Exists(firstRunMarker))
                {
                    File.WriteAllText(firstRunMarker, string.Empty);
                }

                string args = string.Format(
                    "--app=\"{0}\" --user-data-dir=\"{1}\" --window-size=1180,840 --no-first-run --no-default-browser-check",
                    url,
                    profileDir
                );
                ProcessStartInfo psi = new ProcessStartInfo(browserPath, args);
                psi.UseShellExecute = false;
                Process.Start(psi);
            }
            catch
            {
                OpenUrl(url);
            }
        }

        public static void OpenUrl(string url)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(url);
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch
            {
            }
        }
    }

    sealed class ServerController
    {
        private readonly string _baseDir;
        private readonly string _venvPython;
        private readonly string _downloadsDir;
        private readonly string _logsDir;
        private readonly string _logFile;
        private readonly object _logLock = new object();
        private readonly object _procLock = new object();
        private Process _serverProc;

        public const string ServiceUrl = "http://127.0.0.1:8000";
        public const string HealthUrl = "http://127.0.0.1:8000/api/health";

        public ServerController(string baseDir)
        {
            _baseDir = baseDir;
            _venvPython = Path.Combine(_baseDir, ".venv", "Scripts", "python.exe");
            _downloadsDir = Path.Combine(_baseDir, "downloads");
            _logsDir = Path.Combine(_baseDir, "logs");
            _logFile = Path.Combine(_logsDir, "server.log");
        }

        public string BaseDir { get { return _baseDir; } }
        public string DownloadsDir { get { return _downloadsDir; } }
        public string LogFile { get { return _logFile; } }

        public void AppendLog(string line)
        {
            if (line == null) return;
            lock (_logLock)
            {
                try
                {
                    Directory.CreateDirectory(_logsDir);
                    string stamped = string.Format("[{0}] {1}{2}", DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"), line, Environment.NewLine);
                    File.AppendAllText(_logFile, stamped, Encoding.UTF8);
                }
                catch
                {
                }
            }
        }

        public bool IsHealthReady(int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(HealthUrl);
                req.Method = "GET";
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    return resp.StatusCode == HttpStatusCode.OK;
                }
            }
            catch
            {
                return false;
            }
        }

        public bool WaitForHealth(int totalTimeoutMs)
        {
            int elapsed = 0;
            while (elapsed < totalTimeoutMs)
            {
                if (IsHealthReady(1000))
                {
                    return true;
                }

                lock (_procLock)
                {
                    if (_serverProc != null && _serverProc.HasExited)
                    {
                        return false;
                    }
                }

                Thread.Sleep(400);
                elapsed += 400;
            }
            return false;
        }

        public bool EnsureEnvironment(out string errorMessage)
        {
            errorMessage = null;
            Directory.CreateDirectory(_downloadsDir);
            Directory.CreateDirectory(_logsDir);

            if (!File.Exists(_venvPython))
            {
                AppendLog("未检测到 .venv，开始自动创建虚拟环境...");
                int code = RunHiddenCommand("python", "-m venv .venv");
                if (code != 0 || !File.Exists(_venvPython))
                {
                    errorMessage = "自动创建 .venv 虚拟环境失败，请确认本机已安装 Python 3.10+ 并添加到 PATH。";
                    return false;
                }
            }

            int checkCode = RunHiddenCommand(_venvPython, "-c \"import fastapi, uvicorn, yt_dlp, httpx, multipart\"");
            if (checkCode != 0)
            {
                AppendLog("正在安装 requirements.txt 依赖...");
                int pipCode = RunHiddenCommand(_venvPython, "-m pip install -r requirements.txt");
                if (pipCode != 0)
                {
                    errorMessage = "依赖安装失败，请检查网络连接后重试（详情见 logs\\server.log）。";
                    return false;
                }
            }

            return true;
        }

        private int RunHiddenCommand(string fileName, string arguments)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(fileName, arguments);
                psi.WorkingDirectory = _baseDir;
                psi.CreateNoWindow = true;
                psi.UseShellExecute = false;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;

                using (Process p = Process.Start(psi))
                {
                    string stdOut = p.StandardOutput.ReadToEnd();
                    string stdErr = p.StandardError.ReadToEnd();
                    p.WaitForExit();
                    if (!string.IsNullOrEmpty(stdOut)) AppendLog(stdOut.Trim());
                    if (!string.IsNullOrEmpty(stdErr)) AppendLog(stdErr.Trim());
                    return p.ExitCode;
                }
            }
            catch (Exception ex)
            {
                AppendLog("执行命令失败: " + ex.Message);
                return -1;
            }
        }

        public bool StartServer(out string errorMessage)
        {
            errorMessage = null;
            lock (_procLock)
            {
                if (_serverProc != null && !_serverProc.HasExited)
                {
                    return true;
                }

                try
                {
                    AppendLog("=== 启动 VideoDrop 本地服务 (127.0.0.1:8000) ===");
                    ProcessStartInfo psi = new ProcessStartInfo(
                        _venvPython,
                        "-m uvicorn app.main:app --host 127.0.0.1 --port 8000"
                    );
                    psi.WorkingDirectory = _baseDir;
                    psi.CreateNoWindow = true;
                    psi.UseShellExecute = false;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;
                    psi.StandardOutputEncoding = Encoding.UTF8;
                    psi.StandardErrorEncoding = Encoding.UTF8;
                    psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

                    Process proc = new Process();
                    proc.StartInfo = psi;
                    proc.EnableRaisingEvents = true;
                    proc.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        if (!string.IsNullOrEmpty(e.Data)) AppendLog(e.Data);
                    };
                    proc.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        if (!string.IsNullOrEmpty(e.Data)) AppendLog(e.Data);
                    };

                    if (!proc.Start())
                    {
                        errorMessage = "无法启动 Uvicorn 进程。";
                        return false;
                    }

                    proc.BeginOutputReadLine();
                    proc.BeginErrorReadLine();
                    _serverProc = proc;
                    return true;
                }
                catch (Exception ex)
                {
                    errorMessage = "启动本地服务失败: " + ex.Message;
                    AppendLog(errorMessage);
                    return false;
                }
            }
        }

        public void StopServer()
        {
            Process procToStop = null;
            lock (_procLock)
            {
                procToStop = _serverProc;
                _serverProc = null;
            }

            if (procToStop == null) return;

            try
            {
                if (!procToStop.HasExited)
                {
                    int pid = procToStop.Id;
                    try
                    {
                        ProcessStartInfo tk = new ProcessStartInfo("taskkill", string.Format("/PID {0} /T /F", pid));
                        tk.CreateNoWindow = true;
                        tk.UseShellExecute = false;
                        using (Process p = Process.Start(tk))
                        {
                            if (p != null) p.WaitForExit(3000);
                        }
                    }
                    catch
                    {
                    }

                    if (!procToStop.HasExited)
                    {
                        procToStop.Kill();
                        procToStop.WaitForExit(2000);
                    }
                }
                AppendLog("=== 已停止 VideoDrop 本地服务 ===");
            }
            catch
            {
            }
            finally
            {
                procToStop.Dispose();
            }
        }
    }

    sealed class TrayAppContext : ApplicationContext
    {
        private readonly NotifyIcon _trayIcon;
        private readonly ServerController _controller;
        private volatile bool _isExiting = false;

        public TrayAppContext()
        {
            _controller = new ServerController(AppDomain.CurrentDomain.BaseDirectory);

            Icon appIcon = null;
            try
            {
                appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            }
            catch
            {
            }
            if (appIcon == null)
            {
                appIcon = SystemIcons.Application;
            }

            ContextMenuStrip menu = new ContextMenuStrip();

            ToolStripMenuItem openAppItem = new ToolStripMenuItem("打开独立窗口");
            openAppItem.Font = new Font(openAppItem.Font, FontStyle.Bold);
            openAppItem.Click += delegate { Program.OpenStandaloneWindow(_controller.BaseDir, ServerController.ServiceUrl); };

            ToolStripMenuItem openBrowserItem = new ToolStripMenuItem("在浏览器中打开 (备用)");
            openBrowserItem.Click += delegate { Program.OpenUrl(ServerController.ServiceUrl); };

            ToolStripMenuItem openDownloadsItem = new ToolStripMenuItem("打开下载目录 (downloads)");
            openDownloadsItem.Click += delegate
            {
                Directory.CreateDirectory(_controller.DownloadsDir);
                Program.OpenUrl(_controller.DownloadsDir);
            };

            ToolStripMenuItem restartItem = new ToolStripMenuItem("重启服务 (更新 yt-dlp 后使用)");
            restartItem.Click += delegate { RestartAsync(); };

            ToolStripMenuItem viewLogItem = new ToolStripMenuItem("查看运行日志 (server.log)");
            viewLogItem.Click += delegate
            {
                if (File.Exists(_controller.LogFile))
                {
                    Program.OpenUrl(_controller.LogFile);
                }
                else
                {
                    MessageBox.Show("暂无日志文件。", "VideoDrop", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
            };

            ToolStripMenuItem exitItem = new ToolStripMenuItem("退出 VideoDrop");
            exitItem.Click += delegate { ExitApp(); };

            menu.Items.Add(openAppItem);
            menu.Items.Add(openBrowserItem);
            menu.Items.Add(openDownloadsItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(restartItem);
            menu.Items.Add(viewLogItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(exitItem);

            _trayIcon = new NotifyIcon();
            _trayIcon.Icon = appIcon;
            _trayIcon.Text = "VideoDrop 本地视频解析与下载服务";
            _trayIcon.ContextMenuStrip = menu;
            _trayIcon.Visible = true;
            _trayIcon.DoubleClick += delegate { Program.OpenStandaloneWindow(_controller.BaseDir, ServerController.ServiceUrl); };

            ThreadPool.QueueUserWorkItem(delegate { InitialBoot(); });
        }

        private void InitialBoot()
        {
            if (_controller.IsHealthReady(800))
            {
                Program.OpenStandaloneWindow(_controller.BaseDir, ServerController.ServiceUrl);
                ShowBalloon("VideoDrop 已在运行，已为你打开独立窗口。");
                return;
            }

            string err;
            if (!_controller.EnsureEnvironment(out err))
            {
                ShowFatalError(err);
                return;
            }

            if (!_controller.StartServer(out err))
            {
                ShowFatalError(err);
                return;
            }

            if (_controller.WaitForHealth(20000))
            {
                Program.OpenStandaloneWindow(_controller.BaseDir, ServerController.ServiceUrl);
                ShowBalloon("服务已就绪，已呼出独立窗口（右键托盘图标可重启或退出）。");
            }
            else
            {
                ShowFatalError("服务启动超时，请查看运行日志 logs\\server.log。");
            }
        }

        private void RestartAsync()
        {
            ThreadPool.QueueUserWorkItem(delegate
            {
                ShowBalloon("正在重启 VideoDrop 服务...");
                _controller.StopServer();
                Thread.Sleep(300);

                string err;
                if (!_controller.StartServer(out err))
                {
                    ShowFatalError(err);
                    return;
                }

                if (_controller.WaitForHealth(20000))
                {
                    ShowBalloon("服务已重启完成，新版 yt-dlp 已生效。");
                }
                else
                {
                    ShowBalloon("重启超时，请右键查看运行日志。");
                }
            });
        }

        private void ShowBalloon(string text)
        {
            if (_isExiting) return;
            try
            {
                _trayIcon.ShowBalloonTip(2500, "VideoDrop", text, ToolTipIcon.Info);
            }
            catch
            {
            }
        }

        private void ShowFatalError(string message)
        {
            MessageBox.Show(message, "VideoDrop 启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            ExitApp();
        }

        private void ExitApp()
        {
            if (_isExiting) return;
            _isExiting = true;
            _controller.StopServer();
            try
            {
                _trayIcon.Visible = false;
                _trayIcon.Dispose();
            }
            catch
            {
            }
            Application.Exit();
        }
    }
}
