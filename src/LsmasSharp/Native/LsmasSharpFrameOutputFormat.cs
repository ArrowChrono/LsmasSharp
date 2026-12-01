namespace LsmasSharp.Native;

public enum LsmasSharpFrameOutputFormat
{
    Native = 0,
    Gray8 = 1,
    Bgra = 2,
    Rgba = 3,
    Gray8Padded16 = 4,

    /// <summary>Contiguous 8-bit I420 planes in Y, U, V order. Requires native API 1.1.0 or later.</summary>
    Yuv420P8 = 5,
}
