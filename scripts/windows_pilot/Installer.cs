using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

sealed class Installer : Form {
    static readonly string[] Steps = {
        "Verificando el paquete", "Preparando la ventana de Windows", "Preparando Python y FFmpeg",
        "Configurando Python", "Instalando los motores de audio", "Preparando Whisper Base",
        "Preparando Whisper Turbo", "Preparando el reconocimiento de voces",
        "Preparando Nemotron", "Creando el acceso directo"
    };
    static readonly string[] StepDetails = {
        "Se verifica la integridad de los archivos del instalador.",
        "Se prepara y verifica el componente que muestra la aplicación.",
        "Se verifican las descargas guardadas y se obtienen los componentes que falten.",
        "Se extraen los componentes y se prepara el entorno local de Python.",
        "Se descargan y verifican las dependencias, y se comprueba que puedan cargar.",
        "Se prepara el modelo de transcripción en vivo.",
        "Se prepara el modelo de transcripción final. La primera descarga puede tardar varios minutos.",
        "Se verifica el modelo que permite reconocer las voces guardadas.",
        "Se prepara el entorno local de Nemotron y se verifica su funcionamiento en CPU.",
        "Se prepara el acceso a Say2Save desde el escritorio."
    };
    readonly Label heading = new Label(), detail = new Label();
    readonly Button action = new Button();
    readonly ProgressBar bar = new ProgressBar();
    readonly TextBox errors = new TextBox();
    bool busy, finished;

    [STAThread]
    static void Main() {
        Environment.CurrentDirectory = AppDomain.CurrentDomain.BaseDirectory;
        Application.EnableVisualStyles();
        bool first;
        using (var gate = new Mutex(true, @"Local\Say2Save.Setup", out first)) {
            if (first) Application.Run(new Installer());
            else MessageBox.Show("Ya hay una instalación en curso.", "Say2Save");
        }
    }

    internal Installer() {
        Text = "Instalar Say2Save";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = new Font("Segoe UI", 10);
        BackColor = Color.White;
        ForeColor = Color.FromArgb(25, 33, 54);
        ClientSize = new Size(560, 318);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        var brand = new Label { Text = "   S2S    /    Say2Save", BackColor = ForeColor,
            ForeColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        brand.SetBounds(0, 0, 560, 49);
        heading.SetBounds(25, 68, 515, 38);
        heading.Font = new Font("Segoe UI", 15, FontStyle.Bold);
        heading.Text = "Prepará Say2Save en este equipo";
        detail.SetBounds(27, 115, 506, 85);
        detail.Text = "Se instalará en esta carpeta. Conservala después de instalar.\r\nConectate a Internet para descargar los modelos de voz.\r\nLa primera instalación puede tardar varios minutos.";
        bar.SetBounds(28, 209, 504, 10);
        bar.Maximum = Steps.Length;
        errors.SetBounds(27, 111, 506, 124);
        errors.Multiline = errors.ReadOnly = true;
        errors.ScrollBars = ScrollBars.Vertical;
        errors.Visible = false;
        action.SetBounds(323, 254, 209, 42);
        action.BackColor = Color.FromArgb(59, 80, 217);
        action.ForeColor = Color.White;
        action.FlatStyle = FlatStyle.Flat;
        action.FlatAppearance.BorderSize = 0;
        action.Text = "Instalar";
        action.Click += Install;
        FormClosing += (s,e) => { if (busy && e.CloseReason == CloseReason.UserClosing) e.Cancel = true; };
        Controls.AddRange(new Control[] {brand, heading, detail, bar, errors, action});
        AcceptButton = action;
    }

    void Step(int index) {
        heading.Text = Steps[index];
        bar.Style = ProgressBarStyle.Marquee;
        bar.Value = index;
        detail.Text = String.Format("Paso {0} de {1}\r\n\r\n{2}", index + 1, Steps.Length, StepDetails[index]);
    }

    async void Install(object sender, EventArgs args) {
        if (finished) {
            try { Process.Start(Path.GetFullPath("Say2Save.exe")); Close(); }
            catch (Exception e) { MessageBox.Show(e.Message, Text); }
            return;
        }
        busy = true;
        errors.Visible = action.Enabled = false;
        detail.Visible = bar.Visible = true;
        action.Text = "Instalando…";
        Step(0);
        try {
            await Task.Run((Action)RunSetup);
            finished = true;
            bar.Style = ProgressBarStyle.Blocks;
            bar.Value = bar.Maximum;
            heading.Text = "Todo listo";
            detail.Text = "Ya podés trabajar sin conexión. Para volver a abrir la aplicación usá el acceso directo Say2Save del escritorio.";
            action.Text = "Abrir Say2Save";
        } catch (Exception e) {
            heading.Text = "No se pudo completar la instalación";
            detail.Visible = bar.Visible = false;
            errors.Text = e.Message;
            errors.Visible = true;
            action.Text = "Reintentar";
        } finally {
            busy = false;
            action.Enabled = true;
        }
    }

    void RunSetup() {
        var psi = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            @"-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\install.ps1 -BundleOnly") {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true
        };
        var timing = new SetupTiming();
        var progress = new NemotronProgress();
        bool success = false;
        try {
            using (var child = Process.Start(psi)) {
                var error = child.StandardError.ReadToEndAsync();
                string line;
                while ((line = child.StandardOutput.ReadLine()) != null) {
                    if (line.StartsWith("M2N_TIMING:", StringComparison.Ordinal)) {
                        timing.AddBranch(line);
                        continue;
                    }
                    string detailLine = progress.Read(line, StepDetails[8]);
                    if (detailLine != null) {
                        Invoke(new Action(() => {
                            detail.Text = String.Format("Paso 9 de {0}\r\n\r\n{1}", Steps.Length, detailLine);
                        }));
                        continue;
                    }
                    int index;
                    if (line.StartsWith("M2N_STEP:") && int.TryParse(line.Substring(9), out index)
                        && index >= 0 && index < Steps.Length && timing.Advance(index))
                        Invoke(new Action<int>(Step), index);
                }
                child.WaitForExit();
                if (child.ExitCode != 0) {
                    string message = error.Result.Trim();
                    if (message.Length > 2200) message = message.Substring(message.Length - 2200);
                    throw new Exception("Falló la preparación. Revisá el detalle y reintentá en esta carpeta.\r\n" + message);
                }
            }
            success = true;
        } finally {
            timing.Save(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "install-timing.tsv"), success);
        }
    }
}

sealed class NemotronProgress {
    bool waitingAfterError;

    internal string Read(string line, string normalDetail) {
        const string warning = "Falló otro paso. Esperá a que termine Nemotron para reintentar.";
        if (line == "M2N_WAIT:nemotron") {
            waitingAfterError = true;
            return warning;
        }
        if (!line.StartsWith("Say2Save - Preparando Nemotron (", StringComparison.Ordinal))
            return null;
        return line + "\r\n" + (waitingAfterError ? warning : normalDetail);
    }
}

sealed class SetupTiming {
    static readonly Regex BranchMessage = new Regex(
        @"\AM2N_TIMING:(whisper-base|whisper-turbo|titanet|nemotron|models-total):(ok|failed|cached|downloaded):[0-9]{1,9}\.[0-9]{3}\z",
        RegexOptions.CultureInvariant);
    readonly Stopwatch clock = Stopwatch.StartNew();
    readonly List<string> lines = new List<string>();
    int step;
    long stepStart;

    internal SetupTiming() {
        lines.Add("attempt\t" + DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture));
    }

    internal bool Advance(int index) {
        if (index <= step) return false;
        long now = clock.ElapsedMilliseconds;
        RecordStep(now);
        step = index;
        stepStart = now;
        return true;
    }

    internal void AddBranch(string message) {
        if (!BranchMessage.IsMatch(message)) return;
        string[] fields = message.Split(':');
        lines.Add("branch\t" + fields[1] + "\t" + fields[2] + "\t" + fields[3]);
    }

    void RecordStep(long now) {
        lines.Add(String.Format(CultureInfo.InvariantCulture, "step\t{0}\t{1:F3}",
            step + 1, (now - stepStart) / 1000.0));
    }

    internal void Save(string filename, bool success) {
        long now = clock.ElapsedMilliseconds;
        RecordStep(now);
        lines.Add(String.Format(CultureInfo.InvariantCulture, "total\t{0}\t{1:F3}",
            success ? "ok" : "failed", now / 1000.0));
        try { File.AppendAllLines(filename, lines); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
