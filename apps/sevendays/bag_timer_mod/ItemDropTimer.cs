using System;
using System.IO;
using System.Runtime.CompilerServices;
using HarmonyLib;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace Yukibot.BagTimers;

/// <summary>Changes the shared creation timer without retiming saved item entities.</summary>
public sealed class ItemDropTimer : IModApi
{
    private static float lifetimeSeconds;

    public void InitMod(Mod mod)
    {
        if (!GameManager.IsDedicatedServer)
            return;

        string gameDirectory = Path.GetFullPath(Path.Combine(mod.Path, "..", ".."));
        string configurationPath = Path.Combine(gameDirectory, ".yukibot", "bag-timers.json");
        if (!File.Exists(configurationPath))
            return;

        JObject configuration = JObject.Parse(File.ReadAllText(configurationPath));
        if (!configuration.TryGetValue("ItemDropTimer", out JToken? value))
            return;
        if (value.Type != JTokenType.Integer)
            throw new InvalidDataException("ItemDropTimer must be a positive whole number of minutes.");

        long minutes = value.Value<long>();
        float seconds = checked(minutes * 60);
        // Validate the native countdown itself rather than duplicating its minute limit.
        if (minutes < 1 || seconds - 0.05f == seconds)
            throw new InvalidDataException("ItemDropTimer is outside the native countdown's supported range.");

        EnableTimer(seconds);
        Log.Out($"[Yukibot Bag Timers] Item Drop Timer enabled: {minutes} minutes for new drops.");
    }

    // Keep Harmony resolution out of InitMod's JIT compilation when using defaults.
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void EnableTimer(float seconds)
    {
        var target = AccessTools.DeclaredMethod(typeof(GameManager), nameof(GameManager.ItemDropServer),
            new[] { typeof(ItemStack), typeof(Vector3), typeof(Vector3), typeof(Vector3),
                typeof(int), typeof(float), typeof(bool), typeof(int) })
            ?? throw new MissingMethodException("The shared GameManager.ItemDropServer overload is unavailable.");
        lifetimeSeconds = seconds;
        var prefix = new HarmonyMethod(typeof(ItemDropTimer), nameof(SetLifetime)) { priority = Priority.Last };
        new Harmony("Yukibot.BagTimers.ItemDropTimer").Patch(target, prefix: prefix);
    }

    private static void SetLifetime(ref float _lifetime)
    {
        _lifetime = lifetimeSeconds;
    }
}
