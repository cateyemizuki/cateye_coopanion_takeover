using System;
using System.IO;
using System.IO.Pipes;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace TakeoverShell
{
    internal sealed class LaunchOptions
    {
        public string Url { get; set; } = "";
        public string Title { get; set; } = "MaiBot · 陪伴台";
        public string DataDir { get; set; } = "";
        public string IconPath { get; set; } = "";
        public string InstanceId { get; set; } = "cateye-coopanion-takeover-shell";
        public int ParentPid { get; set; } = 0;
        public bool DarkTheme { get; set; } = false;
    }

    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            var opts = ParseArgs(args);
            if (string.IsNullOrWhiteSpace(opts.Url) || !Uri.TryCreate(opts.Url, UriKind.Absolute, out var parsed) ||
                (parsed.Scheme != "http" && parsed.Scheme != "https") || !parsed.IsLoopback)
            {
                MessageBox.Show("无效的本地启动地址（仅允许本机 loopback URL）。", opts.Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }

            if (string.IsNullOrWhiteSpace(opts.DataDir))
            {
                opts.DataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MaiBotTakeoverShell");
            }

            string mutexName = @"Local\" + SanitizeId(opts.InstanceId);
            string pipeName = SanitizeId(opts.InstanceId) + "_pipe";

            using var mutex = new Mutex(true, mutexName, out bool isFirst);
            if (!isFirst)
            {
                TrySignalExistingInstance(pipeName, opts.Url);
                return 0;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using var form = new ShellForm(opts, pipeName);
            Application.Run(form);
            return 0;
        }

        private static LaunchOptions ParseArgs(string[] args)
        {
            var opts = new LaunchOptions();
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a.StartsWith("--url=", StringComparison.Ordinal))
                    opts.Url = a.Substring(6);
                else if (a == "--url" && i + 1 < args.Length)
                    opts.Url = args[++i];
                else if (a.StartsWith("--title=", StringComparison.Ordinal))
                    opts.Title = a.Substring(8);
                else if (a == "--title" && i + 1 < args.Length)
                    opts.Title = args[++i];
                else if (a.StartsWith("--data-dir=", StringComparison.Ordinal))
                    opts.DataDir = a.Substring(11);
                else if (a == "--data-dir" && i + 1 < args.Length)
                    opts.DataDir = args[++i];
                else if (a.StartsWith("--icon=", StringComparison.Ordinal))
                    opts.IconPath = a.Substring(7);
                else if (a == "--icon" && i + 1 < args.Length)
                    opts.IconPath = args[++i];
                else if (a.StartsWith("--instance=", StringComparison.Ordinal))
                    opts.InstanceId = a.Substring(11);
                else if (a == "--instance" && i + 1 < args.Length)
                    opts.InstanceId = args[++i];
                else if (a.StartsWith("--parent-pid=", StringComparison.Ordinal) && int.TryParse(a.Substring(13), out int pid1))
                    opts.ParentPid = pid1;
                else if (a == "--parent-pid" && i + 1 < args.Length && int.TryParse(args[++i], out int pid2))
                    opts.ParentPid = pid2;
                else if (a == "--dark")
                    opts.DarkTheme = true;
            }
            return opts;
        }

        private static string SanitizeId(string id)
        {
            var sb = new StringBuilder(id.Length);
            foreach (char c in id)
            {
                if (char.IsLetterOrDigit(c) || c == '-' || c == '_') sb.Append(c);
                else sb.Append('_');
            }
            return sb.Length > 0 ? sb.ToString() : "TakeoverShell";
        }

        private static void TrySignalExistingInstance(string pipeName, string url)
        {
            try
            {
                using var client = new NamedPipeClientStream(".", pipeName, PipeDirection.Out);
                client.Connect(1200);
                using var writer = new StreamWriter(client, new UTF8Encoding(false));
                writer.WriteLine(url);
                writer.Flush();
            }
            catch
            {
                // Existing instance may be starting or exiting; ignore.
            }
        }
    }
}
