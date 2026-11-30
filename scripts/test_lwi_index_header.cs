#:project ../src/LsmasSharp/LsmasSharp.csproj

using LsmasSharp;

const string version = "<LSMASHWorksIndexVersion=0.0.3.1>";
const string format = "<LibavReaderIndexFile=16>";
var directory = Directory.CreateTempSubdirectory("lsmas-header-");
string path = Path.Combine(directory.FullName, "sample.lwi");
try
{
    File.WriteAllText(path, $"{version}\n{format}\n");
    if (!LwiIndexReader.TryReadHeader(path, out var header) || header != new LwiIndexHeader(0x00000301, 16))
        throw new InvalidDataException($"Expected the Akarin 0.0.3.1 / 16 header, got {header}.");

    foreach (string invalid in new[]
    {
        $"<OtherVersion=0.0.3.1>\n{format}\n",
        $"<LSMASHWorksIndexVersion=0.0..3.1>\n{format}\n",
        $"{version}\n",
        $"{version}\n<LibavReaderIndexFile=invalid>\n"
    })
    {
        File.WriteAllText(path, invalid);
        if (LwiIndexReader.TryReadHeader(path, out _))
            throw new InvalidDataException($"Accepted malformed index header {invalid}");
    }
}
finally
{
    File.Delete(path);
    directory.Delete();
}
