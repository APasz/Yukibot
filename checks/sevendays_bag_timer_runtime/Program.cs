using System.Runtime.CompilerServices;
using HarmonyLib;
using Yukibot.BagTimers;

if (args.Length == 1 && args[0] == "--defaults-without-harmony")
    CheckDefaultsWithoutHarmony();
else
    CheckOverrides();

static (string Root, Mod Mod, string Configuration) CreateTestEnvironment()
{
    string root = Path.Combine(Path.GetTempPath(), "yukibot-bag-runtime-" + Guid.NewGuid());
    string modDirectory = Path.Combine(root, "Mods", "zzzz_Yukibot_BagTimers");
    string configuration = Path.Combine(root, ".yukibot", "bag-timers.json");
    Directory.CreateDirectory(modDirectory);
    Directory.CreateDirectory(Path.GetDirectoryName(configuration)!);
    return (root, new Mod(modDirectory), configuration);
}

[MethodImpl(MethodImplOptions.NoInlining)]
static void CheckDefaultsWithoutHarmony()
{
    var (root, mod, configuration) = CreateTestEnvironment();
    try
    {
        var runtime = new ItemDropTimer();
        runtime.InitMod(mod);
        foreach (string defaults in new[] { "{}", "{\"PlayerBagTimer\":120}" })
        {
            File.WriteAllText(configuration, defaults);
            runtime.InitMod(mod);
        }
        File.WriteAllText(configuration, "{\"ItemDropTimer\":30}");
        GameManager.IsDedicatedServer = false;
        runtime.InitMod(mod);
        if (AppDomain.CurrentDomain.GetAssemblies().Any(assembly => assembly.GetName().Name == "0Harmony"))
            throw new Exception("Default configuration must not load Harmony.");
        Console.WriteLine("Passed defaults without Harmony installed.");
    }
    finally
    {
        Directory.Delete(root, recursive: true);
    }
}

[MethodImpl(MethodImplOptions.NoInlining)]
static void CheckOverrides()
{
    var (root, mod, configuration) = CreateTestEnvironment();
    var runtime = new ItemDropTimer();
    var game = new GameManager();
    var stack = new ItemStack();
    var harmony = new Harmony("Yukibot.BagTimers.ItemDropTimer");

    void Require(bool condition, string message)
    {
        if (!condition)
            throw new Exception(message);
    }

    void ShortDrop(float seconds) => game.ItemDropServer(stack, default, default, 42, seconds, false);
    void LongDrop(float seconds) => game.ItemDropServer(stack, default, default, default, 42, seconds, false, 12);
    void Reset() => harmony.UnpatchSelf();

    try
    {
        runtime.InitMod(mod);
        ShortDrop(60);
        Require(game.Lifetimes.Last() == 60, "Missing configuration must preserve the incoming lifetime.");
        foreach (string defaults in new[] { "{}", "{\"ZombieLootbagTimer\":120}" })
        {
            File.WriteAllText(configuration, defaults);
            runtime.InitMod(mod);
            LongDrop(25);
            Require(game.Lifetimes.Last() == 25, "Default must preserve overhaul-specific durations.");
            Require(!Harmony.GetAllPatchedMethods().Any(), "Default must not install a patch.");
        }

        foreach (string invalid in new[] { "0", "-1", "true", "1.5", "\"60\"", "17477", "9223372036854775807" })
        {
            File.WriteAllText(configuration, "{\"ItemDropTimer\":" + invalid + "}");
            bool rejected = false;
            try { runtime.InitMod(mod); }
            catch (Exception error) when (error is InvalidDataException or OverflowException) { rejected = true; }
            Require(rejected, "Invalid duration accepted: " + invalid);
            Require(!Harmony.GetAllPatchedMethods().Any(), "Invalid configuration must not install a patch.");
        }

        File.WriteAllText(configuration, "{\"ItemDropTimer\":30}");
        GameManager.IsDedicatedServer = false;
        runtime.InitMod(mod);
        ShortDrop(90);
        Require(game.Lifetimes.Last() == 90, "The mod must stay inactive on clients.");
        Require(!Harmony.GetAllPatchedMethods().Any(), "Clients must not install a patch.");
        GameManager.IsDedicatedServer = true;

        float[] existing = game.Lifetimes.ToArray();
        runtime.InitMod(mod);
        Require(game.Lifetimes.SequenceEqual(existing), "Startup must leave existing drops unchanged.");
        var patched = Harmony.GetAllPatchedMethods().ToArray();
        Require(patched.Length == 1 && patched[0].Name == nameof(GameManager.ItemDropServer)
            && patched[0].GetParameters().Length == 8, "Exactly the shared eight-argument overload must be patched.");
        Require(Harmony.GetPatchInfo(patched[0]).Prefixes.Single().priority == Priority.Last,
            "The override must run after normal-priority prefixes.");
        ShortDrop(60);
        LongDrop(12);
        Require(game.Lifetimes.Last() == 1800 && game.Lifetimes[game.Lifetimes.Count - 2] == 1800,
            "Both forwarding and direct drops must receive the configured duration.");
        File.WriteAllText(configuration, "{}");
        ShortDrop(70);
        Require(game.Lifetimes.Last() == 1800, "Configuration must remain cached until restart.");

        Reset(); // Simulate restarting the process: remove Harmony's process-local patches.
        runtime.InitMod(mod);
        ShortDrop(70);
        Require(game.Lifetimes.Last() == 70, "Returning to default must restore native durations after restart.");
        foreach (int minutes in new[] { 1, 17476 })
        {
            File.WriteAllText(configuration, "{\"ItemDropTimer\":" + minutes + "}");
            runtime.InitMod(mod);
            LongDrop(60);
            float seconds = game.Lifetimes.Last();
            Require(seconds == minutes * 60 && seconds - 0.05f < seconds,
                "Boundary durations must be applied and remain capable of counting down.");
            Reset();
        }
        Console.WriteLine("Passed item-drop runtime checks (real Harmony, simulated game creation boundary).");
    }
    finally
    {
        Reset();
        Directory.Delete(root, recursive: true);
    }
}
