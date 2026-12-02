// Isolated WinForms client for Windows desktop entry acceptance tests.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

sealed class Fixture : Form
{
    readonly string directory;
    readonly string log;
    readonly int generation;
    Bitmap image;
    string screen;

    Fixture(string directory)
    {
        this.directory = directory;
        log = Path.Combine(directory, "events.txt");
        string settings = File.ReadAllText(Path.Combine(directory, "scenario.txt"));
        string[] parts = settings.Split('|');
        Text = parts[0];
        generation = File.Exists(log) ? Array.FindAll(File.ReadAllLines(log), s => s.StartsWith("launch|")).Length + 1 : 1;
        Record("launch", generation.ToString());
        AutoScaleMode = AutoScaleMode.None;
        StartPosition = FormStartPosition.Manual;
        Location = new Point(48, 84);
        ClientSize = new Size(960, 540);
        DoubleBuffered = true;
        Shown += delegate {
            Activate();
            if (parts[1] == "recovery" && generation == 1)
                Later(1200, delegate { Record("exit", "unexpected"); Environment.Exit(7); });
            if (parts[1] == "emergency")
                Later(8000, delegate { SetScreen("home"); });
        };
        string firstScreen = parts[1] == "emergency" ? "progress" : "home";
        if (parts[1] == "recovery" && generation <= 2) firstScreen = "unknown";
        SetScreen(firstScreen);
    }

    void Record(string kind, string value)
    {
        File.AppendAllText(log, kind + "|" + value + "|" + Process.GetCurrentProcess().Id + "|"
                           + DateTime.UtcNow.Ticks + Environment.NewLine);
    }

    void SetScreen(string name)
    {
        if (image != null) image.Dispose();
        screen = name;
        image = new Bitmap(Path.Combine(directory, name + ".png"));
        Record("screen", name);
        Invalidate();
    }

    void Later(int delay, Action action)
    {
        Timer timer = new Timer { Interval = delay };
        timer.Tick += delegate { timer.Stop(); timer.Dispose(); action(); };
        timer.Start();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        e.Graphics.DrawImage(image, ClientRectangle);
    }

    int starts;

    protected override void OnMouseUp(MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left) return;
        int x = e.X * 1280 / ClientSize.Width;
        int y = e.Y * 720 / ClientSize.Height;
        if (screen == "home" && x >= 570 && x <= 710 && y >= 565 && y <= 610)
        {
            Record("click", "start");
            if (++starts == 1) SetScreen("dialog");
            else SetScreen("in_game");
        }
        else if (screen == "dialog" && x >= 650 && x <= 850 && y >= 420 && y <= 471)
        {
            Record("click", "confirm");
            SetScreen("progress");
            Later(1400, delegate { SetScreen("home"); });
        }
        else Record("bad_click", screen + ":" + x + "," + y);
    }

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new Fixture(AppDomain.CurrentDomain.BaseDirectory));
    }
}
