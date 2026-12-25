// Run from the repository root with the .NET 10 SDK. Only the build machine needs the game.
#:package CUE4Parse@1.2.2.202612
#:package AssetRipper.TextureDecoder@2.6.2
#:package SkiaSharp@4.159.0
#:package SkiaSharp.NativeAssets.Linux.NoDependencies@4.159.0

using AssetRipper.TextureDecoder.Dxt;
using AssetRipper.TextureDecoder.Rgb.Formats;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.UE4.Versions;
using SkiaSharp;

const int thumbnailSize = 128;
const int minimumSize = 16;
const int webpQuality = 90;
const string library = "/Game/FactoryGame/-Shared/Blueprint/IconLibrary.IconLibrary";

var root = args switch
{
    [] => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
        ".steam/steam/steamapps/common/Satisfactory"),
    [var directory] => directory,
    _ => throw new ArgumentException("Expected the Satisfactory client installation directory.")
};
if (!File.Exists("frontend/package.json") || !Directory.Exists("resources"))
    throw new DirectoryNotFoundException("Run from the Yukibot repository root.");

var packs = Path.Combine(root, "FactoryGame/Content/Paks");
if (!File.Exists(Path.Combine(packs, "FactoryGame-Windows.utoc")))
    throw new FileNotFoundException($"No Satisfactory client in {root}. Dedicated servers omit icon pixels.");

using var provider = new DefaultFileProvider(packs, SearchOption.TopDirectoryOnly,
    new VersionContainer(EGame.GAME_UE5_6), StringComparer.OrdinalIgnoreCase);
provider.Initialize();
provider.Mount();
var icons = provider.LoadPackageObject(library).Get<FStructFallback[]>("mIconData");
var output = Directory.CreateDirectory("resources/blueprint-icons");
var staging = output.CreateSubdirectory(Path.GetRandomFileName());
try
{
    var exported = new HashSet<string>(StringComparer.Ordinal);
    var changed = new List<string>();
    foreach (var icon in icons)
    {
        var id = icon.Get<int>("ID");
        var path = icon.Get<FSoftObjectPath>("Texture").AssetPathName.Text;
        // Sign materials and tiny placeholder swatches have no usable thumbnail.
        if (!provider.TryLoadPackageObject<UTexture2D>(path, out var texture)) continue;
        var mips = texture.PlatformData.Mips;
        if (mips.Length == 0 || Math.Max(mips[0].SizeX, mips[0].SizeY) < minimumSize) continue;

        var name = $"{id}.webp";
        if (id < 0 || !exported.Add(name)) throw new InvalidDataException($"Invalid or duplicate icon ID {id}.");
        using var image = Encode(texture);
        var existing = Path.Combine(output.FullName, name);
        if (File.Exists(existing) && image.AsSpan().SequenceEqual(File.ReadAllBytes(existing))) continue;

        using var file = File.Create(Path.Combine(staging.FullName, name));
        image.SaveTo(file);
        changed.Add(name);
    }

    if (exported.Count == 0) throw new InvalidDataException("No usable Satisfactory icons found.");
    foreach (var name in changed)
        File.Move(Path.Combine(staging.FullName, name), Path.Combine(output.FullName, name), overwrite: true);
    foreach (var old in output.EnumerateFiles("*.webp"))
        if (int.TryParse(Path.GetFileNameWithoutExtension(old.Name), out _) && !exported.Contains(old.Name))
            old.Delete();

    Console.WriteLine($"Exported {exported.Count} of {icons.Length} icons to {output.FullName} ({changed.Count} updated).");
}
finally
{
    staging.Delete(recursive: true);
}

static SKData Encode(UTexture2D texture)
{
    var mips = texture.PlatformData.Mips;
    // Prefer the game's own downsampled texture where available.
    var mip = mips.LastOrDefault(m => Math.Max(m.SizeX, m.SizeY) >= thumbnailSize) ?? mips[0];
    var (width, height) = (mip.SizeX, mip.SizeY);
    var data = mip.BulkData?.Data ?? throw new InvalidDataException(texture.Name);
    using var bitmap = new SKBitmap(width, height, SKColorType.Bgra8888, SKAlphaType.Unpremul);
    var pixels = bitmap.GetPixelSpan();
    switch (texture.Format)
    {
        case EPixelFormat.PF_DXT5:
            DxtDecoder.DecompressDXT5<ColorBGRA<byte>, byte>(data, width, height, pixels);
            break;
        case EPixelFormat.PF_B8G8R8A8:
            if (data.Length != pixels.Length) throw new InvalidDataException($"Unexpected pixel count in {texture.Name}.");
            data.CopyTo(pixels);
            break;
        default:
            throw new NotSupportedException($"{texture.Name} uses {texture.Format}");
    }
    var scale = (double)thumbnailSize / Math.Max(width, height);
    using var smaller = scale < 1 ? bitmap.Resize(
        new SKImageInfo(Math.Max(1, (int)Math.Round(width * scale)), Math.Max(1, (int)Math.Round(height * scale))),
        new SKSamplingOptions(SKFilterMode.Linear)) : null;
    return (smaller ?? bitmap).Encode(SKEncodedImageFormat.Webp, webpQuality)
        ?? throw new InvalidDataException($"Cannot encode {texture.Name}.");
}
