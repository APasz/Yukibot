using System.Xml;
using HarmonyLib;
using Yukibot.Profiles;

string mode = args.Length == 0 ? "steam" : args[0];
string root = Path.Combine(Path.GetTempPath(), "yukibot-profile-runtime-" + Guid.NewGuid());
Directory.CreateDirectory(root);
const string steam = "Steam_76561198000000001";
const string eos = "EOS_00020000000000000000000000000001";
const string other = "Steam_76561198000000002";
string active = mode == "eos" ? eos : steam;
GameIO.SavePath = Path.Combine(root, "World", "Save");

void Require(bool condition, string message)
{
    if (!condition) throw new Exception(message);
}
BinaryReader Input(params string[] values)
{
    var stream = new MemoryStream();
    using (var writer = new BinaryWriter(stream, System.Text.Encoding.UTF8, leaveOpen: true))
        foreach (string value in values) writer.Write(value);
    stream.Position = 0;
    return new BinaryReader(stream);
}
BinaryReader TextInput(string? author, string? owner = null)
{
    var stream = new MemoryStream();
    using (var writer = new BinaryWriter(stream, System.Text.Encoding.UTF8, leaveOpen: true))
    {
        if (owner != null) writer.Write(owner);
        writer.Write(author != null);
        if (author != null)
        {
            writer.Write("Saved text");
            writer.Write(author);
        }
    }
    stream.Position = 0;
    return new BinaryReader(stream);
}

try
{
    var document = new XmlDocument();
    var configuration = document.CreateElement("profile-migrations");
    configuration.SetAttribute("version", "1");
    document.AppendChild(configuration);
    var save = document.CreateElement("save");
    save.SetAttribute("id", "World/Save");
    configuration.AppendChild(save);
    var identity = document.CreateElement("identity");
    identity.SetAttribute("steam", steam);
    identity.SetAttribute("eos", eos);
    identity.SetAttribute("active", mode == "invalid" ? other : active);
    save.AppendChild(identity);
    document.Save(Path.Combine(root, "Profiles.xml"));

    if (mode == "client")
    {
        GameManager.IsDedicatedServer = false;
        new ProfileMigration().InitMod(new Mod(root));
        Require(!Harmony.GetAllPatchedMethods().Any(), "Clients must not install ownership patches.");
    }
    else if (mode == "invalid")
    {
        bool rejected = false;
        try { new ProfileMigration().InitMod(new Mod(root)); }
        catch (InvalidDataException) { rejected = true; }
        Require(rejected, "An invalid active identity must be rejected.");
        Require(!Harmony.GetAllPatchedMethods().Any(), "Invalid configuration must not patch game methods.");
        Require(Log.Messages.Any(message => message.StartsWith("[Yukibot Profiles] FATAL:")), "A startup failure must be visible to Yukibot.");
    }
    else
    {
        new ProfileMigration().InitMod(new Mod(root));
        var patched = Harmony.GetAllPatchedMethods().ToArray();
        Require(patched.Length == 8, "Every simulated persistence reader must be patched exactly once.");
        Require(patched.All(method => method.DeclaringType != typeof(NetPackagePlayerLogin)), "Authentication readers must stay untouched.");
        if (mode == "unselected") GameIO.SavePath = Path.Combine(root, "Another", "Save");
        string expected = mode == "unselected" ? eos : active;

        var secure = new TileEntitySecure();
        using (var reader = Input(eos, other)) secure.read(reader);
        Require(secure.Owner!.CombinedString == expected, "Container ownership was not transferred.");
        Require(secure.Allowed!.CombinedString == other, "An unrelated ACL identity was changed.");
        var feature = new TEFeatureLockable();
        using (var reader = Input(eos)) feature.Read(reader);
        Require(feature.Allowed!.CombinedString == expected, "Composite lock access was not transferred.");
        var vehicle = new EntityVehicle();
        using (var reader = Input(eos)) vehicle.ReadSyncData(reader);
        Require(vehicle.Owner!.CombinedString == expected, "Vehicle ownership was not transferred.");
        var drone = new EntityDrone();
        using (var reader = Input(eos)) drone.Read(reader);
        Require(drone.Owner!.CombinedString == expected, "Drone ownership was not transferred.");
        var turret = new EntityTurret();
        using (var reader = Input(eos)) turret.Read(reader);
        Require(turret.Owner!.CombinedString == expected, "Turret ownership was not transferred.");
        var waypoint = new Waypoint();
        using (var reader = TextInput(eos, owner: eos)) waypoint.Read(reader);
        Require(waypoint.Owner!.CombinedString == expected, "Waypoint ownership was not transferred.");
        Require(waypoint.Label!.Author!.CombinedString == expected, "Waypoint authorship was not transferred.");
        Require(waypoint.Label.Text == "Saved text", "Waypoint text was changed.");
        var sign = new TEFeatureSignable();
        foreach (string author in new[] { eos, steam, other })
        {
            using (var reader = TextInput(author)) sign.Read(reader);
            string expectedAuthor = mode == "unselected" || author == other ? author : active;
            Require(sign.Text!.Author!.CombinedString == expectedAuthor, "Sign authorship was not transferred.");
            Require(sign.Text.Text == "Saved text", "Sign text was changed.");
        }
        using (var reader = TextInput(null)) sign.Read(reader);
        Require(sign.Text == null, "An absent sign text record must stay absent.");
        using (var reader = TextInput(eos))
            Require(AuthoredText.FromStream(reader)!.Author!.CombinedString == eos, "General authored-text reads must not be remapped.");
        using (var reader = Input(steam)) vehicle.ReadSyncData(reader);
        Require(vehicle.Owner!.CombinedString == (mode == "unselected" ? steam : active), "Reverse migration or already-converted identity failed.");
        var login = new NetPackagePlayerLogin();
        using (var reader = Input(eos)) login.read(reader);
        Require(login.Identity!.CombinedString == eos, "Account authentication must not be remapped.");
    }
    Console.WriteLine($"Passed profile ownership runtime checks: {mode} (real Harmony and Unity Mono).");
}
finally
{
    new Harmony("Yukibot.Profiles.Ownership").UnpatchSelf();
    Directory.Delete(root, recursive: true);
}
