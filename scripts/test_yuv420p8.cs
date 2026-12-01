#:project ../src/LsmasSharp/LsmasSharp.csproj

using LsmasSharp;
using LsmasSharp.Native;

if (args is not [var nativeDirectory])
    throw new ArgumentException("Pass the directory containing the native library.");

LsmasSharpNativeLoader.Install(nativeDirectory);
var api = LsmasSharpRuntimeVersions.GetNativeApiVersion();
if ((api >> 16) != 1 || api < 0x010100)
    throw new InvalidOperationException($"This test requires native API 1.1.0 or later in the 1.x series. Loaded 0x{api:X6}.");

byte[] expected =
[
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, // Y
    64, 65, 66, 67,                                                     // U
    192, 193, 194, 195                                                  // V
];
var directory = Directory.CreateTempSubdirectory("lsmas-i420-");
try
{
    var path = Path.Combine(directory.FullName, "frame.y4m");
    using (var writer = new BinaryWriter(File.Create(path)))
    {
        writer.Write("YUV4MPEG2 W4 H4 F25:1 Ip A1:1 C420p10\nFRAME\n"u8);
        foreach (byte sample in expected)
            writer.Write((ushort)((sample << 2) | 3)); // 10-bit input with nonzero low bits
    }

    using var source = LsmasSharpVideoSource.Open(path, new VideoSourceOptions { CacheIndex = false });
    const LsmasSharpFrameOutputFormat format = LsmasSharpFrameOutputFormat.Yuv420P8;
    var tight = source.GetFrame(0, format, out var layout);
    CheckLayout(layout, 4);
    if (!tight.AsSpan().SequenceEqual(expected))
        throw new InvalidDataException($"Unexpected tight I420 pixels: {Convert.ToHexString(tight)}.");

    var padded = source.GetFrameLayout(0, format, dstStride: 8);
    CheckLayout(padded, 8);
    var buffer = new byte[checked((int)padded.RequiredBytes)];
    var copied = source.CopyFrame(0, format, buffer, dstStride: 8);
    CheckLayout(copied, 8);
    var expectedOffset = 0;
    foreach (var plane in copied.Planes)
    {
        for (var row = 0; row < plane.Height; row++)
        {
            var offset = checked((int)plane.Offset) + row * plane.Stride;
            if (!buffer.AsSpan(offset, plane.Width).SequenceEqual(expected.AsSpan(expectedOffset, plane.Width)))
                throw new InvalidDataException($"Unexpected I420 pixels at buffer offset {offset}.");
            expectedOffset += plane.Width;
        }
    }

    var supported = new Version(LsmasSharpRuntimeVersions.SupportedApiVersionString);
    if (supported < new Version(1, 1, 0) ||
        LsmasSharpRuntimeVersions.SupportedApiVersion != ((supported.Major << 16) | (supported.Minor << 8) | supported.Build))
        throw new InvalidDataException($"Inconsistent managed API support for I420: {supported}, 0x{LsmasSharpRuntimeVersions.SupportedApiVersion:X6}.");

    Console.WriteLine($"Native API 0x{api:X6}: tight and padded I420 layouts and pixels passed.");
}
finally
{
    directory.Delete(recursive: true);
}

static void CheckLayout(LsmasSharpFrameBufferLayout layout, int yStride)
{
    const int avPixFmtYuv420P = 0;
    LsmasSharpFramePlaneLayout[] planes =
    [
        new(4, 4, yStride, 0),
        new(2, 2, yStride / 2, 4 * yStride),
        new(2, 2, yStride / 2, 5 * yStride)
    ];
    if (layout.OutputFormat != LsmasSharpFrameOutputFormat.Yuv420P8 || layout.PixelFormat != avPixFmtYuv420P ||
        layout.Width != 4 || layout.Height != 4 || layout.RequiredBytes != 6 * yStride || !layout.Planes.SequenceEqual(planes))
        throw new InvalidDataException($"Unexpected I420 layout: {layout.OutputFormat}, pix_fmt={layout.PixelFormat}, " +
            $"{layout.Width}x{layout.Height}, {layout.RequiredBytes} bytes, planes [{string.Join(", ", layout.Planes)}].");
}
