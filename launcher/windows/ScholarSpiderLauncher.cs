using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.Versioning;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: TargetFramework(".NETFramework,Version=v4.7.2")]

internal static class ScholarSpiderLauncher
{
    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;

    [STAThread]
    private static int Main()
    {
        try
        {
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            string script = Path.Combine(Root, "web", "_launch.py");
            if (!File.Exists(script))
                throw new InvalidOperationException("请将 ScholarSpider.exe 放在完整的项目目录中。");

            string windowId = Guid.NewGuid().ToString();
            string python;
            string url;
            using (var startup = new Mutex(false, @"Local\ScholarSpider.Startup"))
            {
                try
                {
                    startup.WaitOne();
                }
                catch (AbandonedMutexException)
                {
                    // The previous launcher closed. The caller now owns the mutex.
                }
                try
                {
                    python = PreparePython();
                    url = StartServer(python, windowId);
                }
                finally
                {
                    startup.ReleaseMutex();
                }
            }
            string libraries = Path.Combine(Path.GetDirectoryName(python), "webview2");
            AppDomain.CurrentDomain.AssemblyResolve += (sender, args) =>
            {
                string name = new AssemblyName(args.Name).Name;
                if (name == "Microsoft.Web.WebView2.Core" || name == "Microsoft.Web.WebView2.WinForms")
                    return Assembly.LoadFrom(Path.Combine(libraries, name + ".dll"));
                return null;
            };
            return RunWindow(url, windowId);
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "ScholarSpider", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static string PreparePython()
    {
        var assembly = typeof(ScholarSpiderLauncher).Assembly;
        string project = Root.TrimEnd(Path.DirectorySeparatorChar);
        string projectId;
        using (var sha = SHA256.Create())
            projectId = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(project))).Replace("-", "").Substring(0, 24);
        // Native DLL loading can still fail when an extracted dependency has a long path.
        string runtime = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "ScholarSpider", "rt", projectId, assembly.ManifestModule.ModuleVersionId.ToString("N"));
        string executable = Path.Combine(runtime, "python.exe");
        if (File.Exists(executable))
            return executable;

        // Publish the cache only after all files have been extracted.
        string staging = runtime + ".tmp";
        if (Directory.Exists(staging))
            Directory.Delete(staging, true);
        try
        {
            using (Stream payload = assembly.GetManifestResourceStream("ScholarSpider.Python"))
            using (var archive = new ZipArchive(payload, ZipArchiveMode.Read))
                archive.ExtractToDirectory(staging);
            string paths = Path.Combine(staging, "python313._pth");
            var entries = File.ReadAllLines(paths);
            int projectEntry = Array.IndexOf(entries, @"..\..\..");
            if (projectEntry < 0)
                throw new InvalidDataException("The bundled Python runtime is missing its project path.");
            entries[projectEntry] = project;
            File.WriteAllLines(paths, entries, new UTF8Encoding(false));
            Directory.Move(staging, runtime);
            return executable;
        }
        finally
        {
            if (Directory.Exists(staging))
                Directory.Delete(staging, true);
        }
    }

    private static string StartServer(string executable, string windowId)
    {
        var start = new ProcessStartInfo(executable, "-X utf8 -m web._launch --native-window " + windowId);
        start.WorkingDirectory = Root;
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardOutput = true;
        start.RedirectStandardError = true;
        start.StandardOutputEncoding = System.Text.Encoding.UTF8;
        start.StandardErrorEncoding = System.Text.Encoding.UTF8;
        start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        using (Process process = Process.Start(start))
        {
            string url = process.StandardOutput.ReadToEnd().Trim();
            string error = process.StandardError.ReadToEnd().Trim();
            process.WaitForExit();
            Uri endpoint;
            if (process.ExitCode != 0 || !Uri.TryCreate(url, UriKind.Absolute, out endpoint)
                || endpoint.Scheme != Uri.UriSchemeHttp || endpoint.Host != "127.0.0.1")
                throw new InvalidOperationException(error.Length > 0 ? error : "本地网页服务启动失败。");
            return url;
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int RunWindow(string url, string windowId)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window = new ScholarSpiderWindow(new Uri(url), windowId, Path.Combine(Root, "out")))
        {
            Application.Run(window);
            window.ReleasePage();
        }
        return 0;
    }
}
