using System.Runtime.CompilerServices;

public sealed class TileEntityULM_PoweredTrap : TileEntity
{
    [MethodImpl(MethodImplOptions.NoInlining)]
    public override void read(BinaryReader reader) { Owner = PlatformUserIdentifierAbs.FromStream(reader); }
}

public static class H_TileEntity
{
    public static class TileEntityComposite_read
    {
        [MethodImpl(MethodImplOptions.NoInlining)]
        public static bool Prefix(TileEntityComposite __instance, BinaryReader reader)
        {
            __instance.Owner = PlatformUserIdentifierAbs.FromStream(reader);
            return false;
        }
    }
}

public sealed class NetPackageULM_Login
{
    public PlatformUserIdentifierAbs? Identity;
    [MethodImpl(MethodImplOptions.NoInlining)]
    public void read(BinaryReader reader) { Identity = PlatformUserIdentifierAbs.FromStream(reader); }
}
