// Compile with Installer.cs and /main:SetupTimingSmoke. This check opens no windows.
using System;
using System.IO;
using System.Linq;

class SetupTimingSmoke {
    static int Main(string[] args) {
        const string tick = "Say2Save - Preparando Nemotron (15 s)";
        var progress = new NemotronProgress();
        string warning = progress.Read("M2N_WAIT:nemotron", "normal");
        if (String.IsNullOrEmpty(warning) || !progress.Read(tick, "normal").EndsWith(warning) ||
            !progress.Read(tick, "normal").Contains("15 s") ||
            !new NemotronProgress().Read(tick, "normal").EndsWith("normal"))
            throw new Exception("Wait warning must persist only for the failed attempt");
        string path = args[0];
        var first = new SetupTiming();
        if (!first.Advance(4) || first.Advance(4) || first.Advance(3))
            throw new Exception("Step timing must advance only once per step");
        first.AddBranch("M2N_TIMING:nemotron:ok:12.345");
        first.AddBranch("M2N_TIMING:titanet:cached:0.123");
        first.AddBranch("M2N_TIMING:nemotron:ok:12.345 C:\\diagnostic");
        first.AddBranch("M2N_TIMING:unexpected:ok:12.345");
        first.Save(path, true);

        var second = new SetupTiming();
        second.Save(path, false);
        string[] rows = File.ReadAllLines(path);
        if (rows.Count(row => row.StartsWith("attempt\t")) != 2 ||
            rows.Count(row => row.StartsWith("branch\t")) != 2 ||
            !rows.Contains("branch\tnemotron\tok\t12.345") ||
            !rows.Contains("branch\ttitanet\tcached\t0.123") ||
            !rows.Any(row => row.StartsWith("total\tok\t")) ||
            !rows.Any(row => row.StartsWith("total\tfailed\t")) ||
            rows.Any(row => row.Contains("diagnostic")))
            throw new Exception("Setup duration rows do not match the expected safe fields");
        second.Save(Path.Combine(path, "not-a-directory"), false);
        Console.WriteLine("PASS installer step, branch, retry and timing sanitization");
        return 0;
    }
}
