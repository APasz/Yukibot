using System.Runtime.CompilerServices;

// Only the creation boundary is simulated; Harmony and the mod source are real.
public interface IModApi
{
    void InitMod(Mod mod);
}

public sealed class Mod(string path)
{
    public string Path { get; } = path;
}

public sealed class ItemStack;

namespace UnityEngine
{
    public struct Vector3;
}

public sealed class GameManager
{
    public static bool IsDedicatedServer { get; set; } = true;
    public List<float> Lifetimes { get; } = [];

    [MethodImpl(MethodImplOptions.NoInlining)]
    public void ItemDropServer(ItemStack _itemStack, UnityEngine.Vector3 _dropPos,
        UnityEngine.Vector3 _randomPosAdd, int _entityId, float _lifetime, bool _bDropPosIsRelativeToHead)
    {
        ItemDropServer(_itemStack, _dropPos, _randomPosAdd, default, _entityId, _lifetime,
            _bDropPosIsRelativeToHead, -1);
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    public void ItemDropServer(ItemStack _itemStack, UnityEngine.Vector3 _dropPos,
        UnityEngine.Vector3 _randomPosAdd, UnityEngine.Vector3 _initialMotion, int _entityId,
        float _lifetime, bool _bDropPosIsRelativeToHead, int _clientEntityId)
    {
        Lifetimes.Add(_lifetime);
    }
}

public static class Log
{
    public static void Out(string message) => Console.WriteLine(message);
}
