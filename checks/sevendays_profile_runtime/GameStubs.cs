using System.Runtime.CompilerServices;

public interface IModApi { void InitMod(Mod mod); }
public sealed class Mod { public string Path; public Mod(string path) { Path = path; } }
public static class Log
{
    public static readonly List<string> Messages = new List<string>();
    public static void Out(string message) { Messages.Add(message); }
    public static void Error(string message) { Messages.Add(message); }
}
public sealed class GameManager { public static bool IsDedicatedServer = true; }
public enum EnumGamePrefs { GameWorld, GameName }
public static class GamePrefs
{
    public static string GetString(EnumGamePrefs preference)
    {
        return preference == EnumGamePrefs.GameWorld
            ? Path.GetFileName(Path.GetDirectoryName(GameIO.SavePath)) : Path.GetFileName(GameIO.SavePath);
    }
}
public static class GameIO
{
    public static string SavePath = "";
    public static string GetSaveGameDir() { return SavePath; }
}
public sealed class PlatformUserIdentifierAbs
{
    public string CombinedString { get; }
    public PlatformUserIdentifierAbs(string value) { CombinedString = value; }
    public static bool TryFromCombinedString(string value, out PlatformUserIdentifierAbs result)
    {
        result = new PlatformUserIdentifierAbs(value);
        return value.StartsWith("Steam_", StringComparison.Ordinal) || value.StartsWith("EOS_", StringComparison.Ordinal);
    }
    [MethodImpl(MethodImplOptions.NoInlining)]
    public static PlatformUserIdentifierAbs FromStream(BinaryReader reader) { return new PlatformUserIdentifierAbs(reader.ReadString()); }
}
public sealed class AuthoredText
{
    public string Text { get; private set; } = "";
    public PlatformUserIdentifierAbs? Author { get; private set; }
    public void Update(string text, PlatformUserIdentifierAbs? author) { Text = text; Author = author; }
    [MethodImpl(MethodImplOptions.NoInlining)]
    public static AuthoredText? FromStream(BinaryReader reader)
    {
        if (!reader.ReadBoolean()) return null;
        var result = new AuthoredText();
        result.Update(reader.ReadString(), PlatformUserIdentifierAbs.FromStream(reader));
        return result;
    }
}
public class TileEntity
{
    public PlatformUserIdentifierAbs? Owner;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public virtual void read(BinaryReader reader) { Owner = PlatformUserIdentifierAbs.FromStream(reader); }
}
public sealed class TileEntitySecure : TileEntity
{
    public PlatformUserIdentifierAbs? Allowed;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public override void read(BinaryReader reader)
    {
        base.read(reader);
        Allowed = PlatformUserIdentifierAbs.FromStream(reader);
    }
}
public sealed class TileEntityComposite : TileEntity
{
    public bool OriginalRead;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public override void read(BinaryReader reader)
    {
        Owner = PlatformUserIdentifierAbs.FromStream(reader);
        OriginalRead = true;
    }
}
public sealed class TEFeatureLockable
{
    public PlatformUserIdentifierAbs? Allowed;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void Read(BinaryReader reader) { Allowed = PlatformUserIdentifierAbs.FromStream(reader); }
}
public sealed class TEFeatureSignable
{
    public AuthoredText? Text;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void Read(BinaryReader reader) { Text = AuthoredText.FromStream(reader); }
}
public class EntityVehicle
{
    public PlatformUserIdentifierAbs? Owner;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void ReadSyncData(BinaryReader reader) { Owner = PlatformUserIdentifierAbs.FromStream(reader); }
}
public sealed class EntityDrone
{
    public PlatformUserIdentifierAbs? Owner;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void Read(BinaryReader reader) { Owner = PlatformUserIdentifierAbs.FromStream(reader); }
}
public sealed class EntityTurret
{
    public PlatformUserIdentifierAbs? Owner;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void Read(BinaryReader reader) { Owner = PlatformUserIdentifierAbs.FromStream(reader); }
}
public sealed class Waypoint
{
    public PlatformUserIdentifierAbs? Owner;
    public AuthoredText? Label;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void Read(BinaryReader reader)
    {
        Owner = PlatformUserIdentifierAbs.FromStream(reader);
        Label = AuthoredText.FromStream(reader);
    }
}
public sealed class NetPackagePlayerLogin
{
    public PlatformUserIdentifierAbs? Identity;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void read(BinaryReader reader) { Identity = PlatformUserIdentifierAbs.FromStream(reader); }
}
