using System.Diagnostics;
using System.Drawing;
using System.Net.Sockets;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;

namespace FamilyShell;

internal static class Program
{
    private const int Port = 8760;
    private const string Url = "http://127.0.0.1:8760/";

    internal static void Log(string msg)
    {
        try
        {
            File.AppendAllText(
                Path.Combine(AppContext.BaseDirectory, "shell.log"),
                DateTime.Now.ToString("HH:mm:ss") + " " + msg + "\n");
        }
        catch { }
    }

    [STAThread]
    private static void Main()
    {
        // single-instance：已有窗口在跑就直接退出，避免两个实例抢 8760 端口
        using var mutex = new System.Threading.Mutex(true,
            "FamilyShell_SingleInstance", out bool isFirst);
        if (!isFirst) return;
        Log("Main 进入");
        var crashLog = Path.Combine(AppContext.BaseDirectory, "shell-error.log");
        AppDomain.CurrentDomain.UnhandledException += (_, e) =>
        {
            try
            {
                File.AppendAllText(crashLog,
                    DateTime.Now + " UNHANDLED: " + e.ExceptionObject + "\n");
            }
            catch { }
        };
        Application.ThreadException += (_, e) =>
        {
            try
            {
                File.AppendAllText(crashLog,
                    DateTime.Now + " UI: " + e.Exception + "\n");
            }
            catch { }
        };
        try
        {
            ApplicationConfiguration.Initialize();
            Application.Run(new MainForm());
        }
        catch (Exception ex)
        {
            try { File.AppendAllText(crashLog, DateTime.Now + " FATAL: " + ex + "\n"); }
            catch { }
            MessageBox.Show(ex.Message, "家庭 启动失败");
        }
    }

    // ---------- 供窗体使用 ----------
    internal static string FindAppRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        for (var i = 0; i < 6 && dir != null; i++)
        {
            if (File.Exists(Path.Combine(dir.FullName, "src", "server.py")))
                return dir.FullName;
            dir = dir.Parent;
        }
        return AppContext.BaseDirectory;
    }

    internal static string FindPython(string root)
    {
        var bundled = Path.Combine(root, "python", "python.exe");
        if (File.Exists(bundled)) return bundled;

        var local = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
            @".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe");
        if (File.Exists(local)) return local;

        foreach (var name in new[] { "python.exe", "python3.exe" })
        {
            var pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (var p in pathEnv.Split(Path.PathSeparator))
            {
                try
                {
                    var candidate = Path.Combine(p.Trim(), name);
                    if (File.Exists(candidate)) return candidate;
                }
                catch { /* 忽略非法 PATH 项 */ }
            }
        }
        return null;
    }

    internal static bool PortOpen()
    {
        try
        {
            using var c = new TcpClient();
            var task = c.ConnectAsync("127.0.0.1", Port);
            return task.Wait(300) && c.Connected;
        }
        catch { return false; }
    }

    internal static Process StartServer(string root, string python)
    {
        var psi = new ProcessStartInfo
        {
            FileName = python,
            Arguments = "server.py",
            WorkingDirectory = Path.Combine(root, "src"),
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        return Process.Start(psi);
    }

    internal static bool WaitPort(int timeoutMs = 20000)
    {
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < timeoutMs)
        {
            if (PortOpen()) return true;
            Thread.Sleep(300);
        }
        return false;
    }

    internal const string HomeUrl = Url;
}

internal sealed class MainForm : Form
{
    private readonly WebView2 _web = new();
    private Process _server;
    private bool _ownedServer;

    public MainForm()
    {
        Text = "家庭 · Family";
        Width = 1280;
        Height = 860;
        MinimumSize = new Size(900, 600);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(245, 246, 250);

        _web.Dock = DockStyle.Fill;
        Controls.Add(_web);
        Load += async (_, _) => await BootAsync();
        FormClosing += (_, _) => StopServer();
    }

    private async Task BootAsync()
    {
        Program.Log("BootAsync 开始");
        var root = Program.FindAppRoot();
        Program.Log("root=" + root);

        if (!Program.PortOpen())
        {
            var python = Program.FindPython(root);
            Program.Log("python=" + (python ?? "未找到"));
            if (python == null)
            {
                MessageBox.Show(
                    "找不到 Python。\n\n请把 python 放到程序目录下的 python\\ 里，" +
                    "或安装 Python 3.10+ 并加入 PATH。",
                    "家庭", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
                return;
            }
            try
            {
                _server = Program.StartServer(root, python);
                _ownedServer = true;
            }
            catch (Exception ex)
            {
                MessageBox.Show("启动服务失败：\n" + ex.Message,
                    "家庭", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
                return;
            }
            if (!Program.WaitPort())
            {
                MessageBox.Show("服务 20 秒内没有就绪，可能是端口被占用或 Python 依赖缺失。",
                    "家庭", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        var env = await Microsoft.Web.WebView2.Core.CoreWebView2Environment
            .CreateAsync(browserExecutableFolder: null,
                         userDataFolder: Path.Combine(root, "data", "webview2"));
        Program.Log("WebView2 环境已创建");
        await _web.EnsureCoreWebView2Async(env);
        Program.Log("CoreWebView2 就绪");
        _web.CoreWebView2.Settings.AreDevToolsEnabled = false;
        _web.CoreWebView2.Settings.IsStatusBarEnabled = false;
        _web.Source = new Uri(Program.HomeUrl);
        Program.Log("已导航到 " + Program.HomeUrl);
    }

    private void StopServer()
    {
        if (!_ownedServer || _server == null) return;
        try
        {
            if (!_server.HasExited) _server.Kill(entireProcessTree: true);
        }
        catch { /* 退出时忽略 */ }
    }
}
