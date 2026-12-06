using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class ScholarSpiderWindow : Form
{
    private const int RestoreWindow = 9; // SW_RESTORE

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr window, int command);

    private readonly Uri endpoint;
    private readonly string windowId;
    private readonly string preference;
    private readonly WebView2 browser = new WebView2();
    private readonly Timer closeDialogTimer = new Timer { Interval = 4000 };
    private bool startupFailed;
    private bool closeApproved;
    private bool closeRequested;
    private bool closeDialogReady;
    private bool navigationComplete;

    public ScholarSpiderWindow(Uri endpoint, string windowId, string appData)
    {
        this.endpoint = endpoint;
        this.windowId = windowId;
        preference = Path.Combine(appData, "skip-close-reminder");
        Text = "ScholarSpider";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(1200, 800);
        MinimumSize = new Size(640, 480);
        WindowState = FormWindowState.Maximized;
        browser.Dock = DockStyle.Fill;
        Controls.Add(browser);
        closeDialogTimer.Tick += (sender, args) =>
        {
            closeDialogTimer.Stop();
            if (!closeRequested)
                return;
            closeApproved = true;
            Close();
        };
        FormClosed += (sender, args) => closeDialogTimer.Dispose();
        Shown += async (sender, args) =>
        {
            try
            {
                var environment = await CoreWebView2Environment.CreateAsync(
                    null, Path.Combine(appData, "webview2-profile"));
                if (IsDisposed)
                    return;
                await browser.EnsureCoreWebView2Async(environment);
                if (IsDisposed)
                    return;
                var view = browser.CoreWebView2;
                view.NavigationStarting += (s, navigation) =>
                {
                    if (IsAppPage(navigation.Uri))
                    {
                        navigationComplete = false;
                        closeDialogReady = false;
                        return;
                    }
                    navigation.Cancel = true;
                    OpenLink(navigation.Uri);
                };
                view.NavigationCompleted += (s, navigation) =>
                {
                    navigationComplete = true;
                    if (closeRequested && !closeDialogReady)
                        StartCloseTimer();
                };
                view.NewWindowRequested += (s, request) =>
                {
                    request.Handled = true;
                    OpenLink(request.Uri);
                };
                view.WebMessageReceived += (s, message) =>
                {
                    if (!IsAppPage(message.Source))
                        return;
                    string command;
                    try { command = message.TryGetWebMessageAsString(); }
                    catch (ArgumentException) { return; }
                    switch (command)
                    {
                        case "close-dialog-ready":
                            closeDialogReady = true;
                            view.PostWebMessageAsString(File.Exists(preference)
                                ? "close-reminder-skipped" : "close-reminder-enabled");
                            if (closeRequested)
                            {
                                StartCloseTimer();
                                ShowCloseDialog();
                            }
                            break;
                        case "close-dialog-shown":
                            if (closeRequested)
                                closeDialogTimer.Stop();
                            break;
                        case "request-close":
                            BeginInvoke(new Action(Close));
                            break;
                        case "cancel-close":
                            closeRequested = false;
                            closeDialogTimer.Stop();
                            break;
                        case "confirm-close-and-skip":
                        case "confirm-close":
                            if (command == "confirm-close-and-skip" && !SavePreference(true))
                            {
                                closeRequested = false;
                                break;
                            }
                            closeApproved = true;
                            BeginInvoke(new Action(Close));
                            break;
                        case "restore-close-reminder":
                            if (SavePreference(false))
                                view.PostWebMessageAsString("close-reminder-enabled");
                            break;
                    }
                };
                await view.AddScriptToExecuteOnDocumentCreatedAsync(
                    "if (location.origin === '" + endpoint.GetLeftPart(UriPartial.Authority) + "') {"
                    + "window.scholarSpiderWindowId = '" + windowId + "';"
                    + "window.scholarSpiderCloseBridge = true;}");
                if (!IsDisposed)
                    view.Navigate(endpoint.AbsoluteUri);
            }
            catch (Exception error)
            {
                if (IsDisposed)
                    return;
                startupFailed = true;
                MessageBox.Show(this, "网页窗口启动失败。请检查 Microsoft Edge WebView2 Runtime。\n\n"
                    + error.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        };
    }

    protected override void OnFormClosing(FormClosingEventArgs args)
    {
        if (args.CloseReason == CloseReason.UserClosing && !startupFailed && !closeApproved
            && !File.Exists(preference))
        {
            args.Cancel = true;
            closeRequested = true;
            StartCloseTimer();
            if (closeDialogReady)
                ShowCloseDialog();
        }
        base.OnFormClosing(args);
        if (!args.Cancel)
            Hide();
    }

    private void StartCloseTimer()
    {
        closeDialogTimer.Stop();
        // A cold WebView2 process can take longer to open than an existing page.
        closeDialogTimer.Interval = navigationComplete || closeDialogReady ? 4000 : 15000;
        closeDialogTimer.Start();
    }

    private void ShowCloseDialog()
    {
        if (WindowState == FormWindowState.Minimized)
            ShowWindow(Handle, RestoreWindow);
        Activate();
        try { browser.CoreWebView2.PostWebMessageAsString("show-close-dialog"); }
        catch (InvalidOperationException) { } // The timer can close a failed WebView.
    }

    private bool SavePreference(bool skip)
    {
        try
        {
            if (skip)
                File.WriteAllText(preference, "1");
            else
                File.Delete(preference);
            return true;
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        browser.CoreWebView2.PostWebMessageAsString("close-reminder-save-failed");
        return false;
    }

    private bool IsAppPage(string address)
    {
        Uri url;
        return Uri.TryCreate(address, UriKind.Absolute, out url)
            && endpoint.GetLeftPart(UriPartial.Authority) == url.GetLeftPart(UriPartial.Authority);
    }

    private void OpenLink(string address)
    {
        Uri url;
        if (!Uri.TryCreate(address, UriKind.Absolute, out url)
            || (url.Scheme != Uri.UriSchemeHttp && url.Scheme != Uri.UriSchemeHttps))
            return;
        try { Process.Start(new ProcessStartInfo(url.AbsoluteUri) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception error)
        {
            MessageBox.Show(this, error.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    public void ReleasePage()
    {
        try
        {
            var request = (HttpWebRequest)WebRequest.Create(new Uri(endpoint, "api/page/close"));
            request.Proxy = null;
            request.Method = "POST";
            request.ContentType = "application/json";
            request.Timeout = 750;
            request.ReadWriteTimeout = 750;
            var body = Encoding.UTF8.GetBytes("{\"page\":\"" + windowId + "\"}");
            request.ContentLength = body.Length;
            using (var stream = request.GetRequestStream())
                stream.Write(body, 0, body.Length);
            using (request.GetResponse()) { }
        }
        catch (WebException) { }
    }
}
