using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

sealed class Installer : Form {
    static readonly string[] Steps = {
        "Verificando el paquete", "Preparando la ventana de Windows", "Descargando Python y FFmpeg",
        "Configurando Python", "Instalando los motores de audio", "Preparando Whisper Base",
        "Preparando Whisper Turbo", "Preparando el reconocimiento de voces",
        "Preparando Nemotron", "Creando el acceso directo"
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
        bar.Style = index == 8 ? ProgressBarStyle.Marquee : ProgressBarStyle.Blocks;
        bar.Value = index;
        detail.Text = String.Format("Paso {0} de {1}  ·  Mantené la conexión a Internet.\r\n\r\nLas descargas grandes pueden tardar varios minutos.", index + 1, Steps.Length);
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
        using (var child = Process.Start(psi)) {
            var error = child.StandardError.ReadToEndAsync();
            string line;
            while ((line = child.StandardOutput.ReadLine()) != null) {
                if (line.StartsWith("Say2Save - Preparando Nemotron (", StringComparison.Ordinal)) {
                    string progress = line;
                    Invoke(new Action(() => {
                        detail.Text = progress + "\r\n\r\nDespués de la descarga se prepara el entorno local. Puede tardar varios minutos.";
                    }));
                    continue;
                }
                int index;
                if (line.StartsWith("M2N_STEP:") && int.TryParse(line.Substring(9), out index)
                    && index >= 0 && index < Steps.Length) Invoke(new Action<int>(Step), index);
            }
            child.WaitForExit();
            if (child.ExitCode != 0) {
                string message = error.Result.Trim();
                if (message.Length > 2200) message = message.Substring(message.Length - 2200);
                throw new Exception("Falló la preparación. Revisá el detalle y reintentá en esta carpeta.\r\n" + message);
            }
        }
    }
}
