using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed class MeetingWindow : Form {
    readonly Label status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
        Text = "Iniciando Say2Save…", Font = new Font("Segoe UI", 14) };
    readonly WebView2 view = new WebView2 { Dock = DockStyle.Fill };
    Process server;
    string origin;
    bool stopping, done;
    volatile bool alreadyRunning;
    const string Shutdown = "/api/application/shutdown";

    [STAThread]
    static int Main(string[] args) {
        Environment.CurrentDirectory = AppDomain.CurrentDomain.BaseDirectory;
        if (args.Length == 1 && args[0] == "--check-runtime") {
            try { CoreWebView2Environment.GetAvailableBrowserVersionString(); return 0; }
            catch { return 1; }
        }
        foreach (string backup in Directory.EnumerateDirectories(".", ".s2s-backup-*")) {
            if (!File.Exists(Path.Combine(backup, "pending.json"))) continue;
            MessageBox.Show("Hay una actualización pendiente. Si se interrumpió, volvé a ejecutar Actualizar.bat desde el paquete nuevo.", "Say2Save");
            return 1;
        }
        Application.EnableVisualStyles();
        Application.Run(new MeetingWindow());
        return 0;
    }

    internal MeetingWindow() {
        Text = "Say2Save";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.White;
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1200, 800);
        WindowState = FormWindowState.Maximized;
        Controls.Add(status);
        Controls.Add(view);
        status.BringToFront();
        Shown += Launch;
        FormClosing += ConfirmExit;
    }

    async void Launch(object sender, EventArgs args) {
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, Path.GetFullPath(".webview"));
            if (done) return;
            await view.EnsureCoreWebView2Async(env);
            if (done) return;
            var core = view.CoreWebView2;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.NavigationStarting += (s,e) => {
                if (origin == null || !e.Uri.StartsWith(origin + "/", StringComparison.Ordinal)) e.Cancel = true;
            };
            core.WebResourceResponseReceived += (s,e) => {
                if (e.Request.Uri == origin + Shutdown && e.Request.Method == "POST" && e.Response.StatusCode == 200)
                    BeginInvoke(new Action(ShowStopping));
            };
            var psi = new ProcessStartInfo(Path.GetFullPath(@".venv\Scripts\python.exe"),
                "-I -u -m local_meeting_ai --no-browser --host 127.0.0.1") {
                CreateNoWindow = true, UseShellExecute = false,
                RedirectStandardOutput = true, RedirectStandardError = true
            };
            string media = Path.GetFullPath(@"payload\ffmpeg");
            psi.EnvironmentVariables["PATH"] = media + ";" + psi.EnvironmentVariables["PATH"];
            psi.EnvironmentVariables["M2N_FFMPEG_PATH"] = Path.Combine(media, "ffmpeg.exe");
            psi.EnvironmentVariables["HF_HUB_OFFLINE"] = "1";
            psi.EnvironmentVariables["TRANSFORMERS_OFFLINE"] = "1";
            server = Process.Start(psi);
            server.ErrorDataReceived += (s,e) => {
                if (e.Data != null && e.Data.Contains("already running at")) alreadyRunning = true;
            };
            server.BeginErrorReadLine();
            server.OutputDataReceived += (s,e) => {
                if (e.Data == null) return;
                var match = Regex.Match(e.Data, @"^(?:Say2Save|Meet2Notes) is starting at (http://127\.0\.0\.1:\d{1,5})$");
                if (match.Success) BeginInvoke(new Action<string>(OpenWhenReady), match.Groups[1].Value);
            };
            server.BeginOutputReadLine();
            await Task.Run((Action)server.WaitForExit);
            if (alreadyRunning) MessageBox.Show("Say2Save ya está abierto.", Text);
            else if (server.ExitCode != 0 || origin == null)
                MessageBox.Show("No se pudo ejecutar Say2Save. Comprobá que el puerto esté libre. Usá start.bat para ver el diagnóstico.", Text);
        } catch (Exception e) {
            MessageBox.Show(e.Message, Text);
        }
        done = true;
        Close();
    }

    async Task<bool> Request(string route, string method) {
        try {
            var req = (HttpWebRequest)WebRequest.Create(origin + route);
            req.Proxy = null;
            req.AllowAutoRedirect = false;
            req.Method = method;
            req.KeepAlive = false;
            req.Timeout = 2500;
            if (method == "POST") req.ContentLength = 0;
            using (var response = (HttpWebResponse)await Task.Run(() => req.GetResponse()))
                return response.StatusCode == HttpStatusCode.OK;
        } catch (WebException) { return false; }
    }

    async void OpenWhenReady(string url) {
        if (done || origin != null) return;
        origin = url;
        while (!done && !stopping && !server.HasExited) {
            if (await Request("/api/health", "GET")) {
                if (!done && !stopping && !server.HasExited) {
                    view.Source = new Uri(origin + "/meetings");
                    view.BringToFront();
                }
                return;
            }
            await Task.Delay(250);
        }
    }

    void ShowStopping() {
        if (stopping || done) return;
        stopping = true;
        status.Text = "Cerrando Say2Save…";
        status.BringToFront();
        view.Dispose();
    }

    async void ConfirmExit(object sender, FormClosingEventArgs e) {
        // WM_CLOSE can arrive as TaskManagerClosing even from a normal window manager.
        if (done || e.CloseReason == CloseReason.WindowsShutDown) return;
        e.Cancel = true;
        if (stopping) return;
        if (origin == null) {
            if (server == null) {
                done = true;
                e.Cancel = false;
            } else status.Text = "Esperá a que termine el inicio para apagar Say2Save.";
            return;
        }
        if (MessageBox.Show("Se detendrán la grabación y las tareas en curso. ¿Apagar Say2Save?",
            Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
        if (done || stopping || server.HasExited) return;
        if (await Request(Shutdown, "POST")) ShowStopping();
        else if (!done && !stopping) MessageBox.Show("No se pudo confirmar el cierre. Volvé a intentarlo.", Text);
    }
}
