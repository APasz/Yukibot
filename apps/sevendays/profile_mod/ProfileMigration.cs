using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Reflection.Emit;
using System.Xml;
using HarmonyLib;

namespace Yukibot.Profiles;

/// <summary>Retarget stored ownership as the game deserializes saved world objects.</summary>
public sealed class ProfileMigration : IModApi
{
    private static readonly Dictionary<string, Dictionary<string, PlatformUserIdentifierAbs>> Saves =
        new Dictionary<string, Dictionary<string, PlatformUserIdentifierAbs>>(StringComparer.Ordinal);
    private static Dictionary<string, PlatformUserIdentifierAbs>? activeMappings;
    private static string? activeWorld;
    private static string? activeSave;
    private static readonly MethodInfo RemapMethod = AccessTools.Method(typeof(ProfileMigration), nameof(Remap));
    private static readonly MethodInfo RemapTextMethod = AccessTools.Method(typeof(ProfileMigration), nameof(RemapText));

    public void InitMod(Mod mod)
    {
        if (!GameManager.IsDedicatedServer)
            return;
        try
        {
            LoadMappings(Path.Combine(mod.Path, "Profiles.xml"));
            if (Saves.Count == 0)
                return;
            var harmony = new Harmony("Yukibot.Profiles.Ownership");
            int patched = 0;
            Assembly game = typeof(GameManager).Assembly;
            foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies().Where(
                candidate => candidate == game || candidate.GetName().Name == "UndeadLegacy"))
            {
                foreach (Type type in assembly.GetTypes().Where(type => IsStoredObject(type) || IsUlCompositeReader(type)))
                {
                    foreach (MethodInfo method in type.GetMethods(AccessTools.allDeclared))
                    {
                        if (method.IsAbstract || method.GetMethodBody() == null || !IsStoredReader(type, method))
                            continue;
                        if (!PatchProcessor.GetOriginalInstructions(method).Any(instruction => GetReadRemapper(instruction) != null))
                            continue;
                        harmony.Patch(method, transpiler: new HarmonyMethod(typeof(ProfileMigration), nameof(RetargetReads)));
                        patched++;
                    }
                }
            }
            if (patched == 0)
                throw new MissingMethodException("No supported saved ownership readers were found.");
            Log.Out($"[Yukibot Profiles] Ownership remapping enabled for {Saves.Count} saves; {patched} readers patched.");
        }
        catch (Exception error)
        {
            Log.Error($"[Yukibot Profiles] FATAL: {error}");
            throw;
        }
    }

    private static bool IsStoredObject(Type type)
    {
        return typeof(TileEntity).IsAssignableFrom(type)
            || type.Name.StartsWith("TEFeature", StringComparison.Ordinal)
            || typeof(EntityVehicle).IsAssignableFrom(type)
            || typeof(EntityDrone).IsAssignableFrom(type)
            || typeof(EntityTurret).IsAssignableFrom(type)
            || type == typeof(Waypoint);
    }

    private static bool IsStoredReader(Type type, MethodInfo method)
    {
        // UL's prefix replaces the original container reader entirely.
        return (IsStoredObject(type) && method.Name.StartsWith("read", StringComparison.OrdinalIgnoreCase))
            || (IsUlCompositeReader(type) && method.Name == "Prefix");
    }

    private static bool IsUlCompositeReader(Type type)
    {
        return type.Assembly.GetName().Name == "UndeadLegacy" && type.FullName == "H_TileEntity+TileEntityComposite_read";
    }

    private static MethodInfo? GetReadRemapper(CodeInstruction instruction)
    {
        if (instruction.opcode != OpCodes.Call || !(instruction.operand is MethodInfo method) || method.Name != "FromStream")
            return null;
        if (method.DeclaringType == typeof(PlatformUserIdentifierAbs) && method.ReturnType == typeof(PlatformUserIdentifierAbs))
            return RemapMethod;
        if (method.DeclaringType == typeof(AuthoredText) && method.ReturnType == typeof(AuthoredText))
            return RemapTextMethod;
        return null;
    }

    private static IEnumerable<CodeInstruction> RetargetReads(IEnumerable<CodeInstruction> instructions)
    {
        foreach (CodeInstruction instruction in instructions)
        {
            yield return instruction;
            MethodInfo? remapper = GetReadRemapper(instruction);
            if (remapper != null)
                yield return new CodeInstruction(OpCodes.Call, remapper);
        }
    }

    private static AuthoredText? RemapText(AuthoredText? original)
    {
        if (original != null)
            original.Update(original.Text, Remap(original.Author));
        return original;
    }

    private static PlatformUserIdentifierAbs? Remap(PlatformUserIdentifierAbs? original)
    {
        if (original == null)
            return null;
        string world = GamePrefs.GetString(EnumGamePrefs.GameWorld);
        string save = GamePrefs.GetString(EnumGamePrefs.GameName);
        if (activeWorld != world || activeSave != save)
        {
            string savePath = Path.GetFullPath(GameIO.GetSaveGameDir()).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string saveKey = Path.GetFileName(Path.GetDirectoryName(savePath)) + "/" + Path.GetFileName(savePath);
            Saves.TryGetValue(saveKey, out activeMappings);
            activeWorld = world;
            activeSave = save;
        }
        return activeMappings != null && activeMappings.TryGetValue(original.CombinedString, out var replacement) ? replacement : original;
    }

    private static void LoadMappings(string path)
    {
        var settings = new XmlReaderSettings { DtdProcessing = DtdProcessing.Prohibit, XmlResolver = null };
        var document = new XmlDocument { XmlResolver = null };
        using (XmlReader reader = XmlReader.Create(path, settings))
            document.Load(reader);
        XmlElement root = document.DocumentElement ?? throw new InvalidDataException("Missing profile mappings.");
        if (root.Name != "profile-migrations" || root.GetAttribute("version") != "1")
            throw new InvalidDataException("Unsupported profile mapping format.");
        foreach (XmlElement save in root.SelectNodes("save")!)
        {
            var mappings = new Dictionary<string, PlatformUserIdentifierAbs>(StringComparer.Ordinal);
            foreach (XmlElement identity in save.SelectNodes("identity")!)
            {
                string steam = identity.GetAttribute("steam");
                string eos = identity.GetAttribute("eos");
                string active = identity.GetAttribute("active");
                if ((active != steam && active != eos)
                    || !PlatformUserIdentifierAbs.TryFromCombinedString(steam, out _)
                    || !PlatformUserIdentifierAbs.TryFromCombinedString(eos, out _)
                    || !PlatformUserIdentifierAbs.TryFromCombinedString(active, out var target))
                    throw new InvalidDataException("Invalid Steam/EOS profile mapping.");
                mappings.Add(steam, target);
                mappings.Add(eos, target);
            }
            string key = save.GetAttribute("id");
            string[] parts = key.Split('/');
            if (parts.Length != 2 || parts.Any(part => string.IsNullOrEmpty(part) || part == "." || part == ".."))
                throw new InvalidDataException("Invalid world/save identifier.");
            Saves.Add(key, mappings);
        }
    }
}
