"""Run the C# checks in the server's Unity Mono without starting a game server."""

import argparse
import ctypes
import os
from pathlib import Path
import platform


def run(
    game_directory: Path, *, without_harmony: bool = False, executable: Path | None = None,
    arguments: tuple[str, ...] = (),
) -> int:
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("This Unity Mono test launcher requires Linux x86_64.")
    root = game_directory.resolve()
    mono_root = root / "7DaysToDieServer_Data/MonoBleedingEdge"
    native = mono_root / "x86_64"
    managed = root / "7DaysToDieServer_Data/Managed"
    executable = (executable or Path(__file__).resolve().parent / "bin/Release/net48/RuntimeChecks.exe").resolve()
    for path in (executable, managed / "mscorlib.dll", native / "libmonobdwgc-2.0.so"):
        if not path.is_file():
            raise FileNotFoundError(f"Build the runtime checks and supply an installed server: {path}")

    mono = ctypes.CDLL(str(native / "libmonobdwgc-2.0.so"), mode=ctypes.RTLD_GLOBAL)
    mono.mono_set_dirs.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    mono.mono_set_dirs.restype = None
    mono.mono_set_dirs(os.fsencode(native), os.fsencode(mono_root / "etc"))
    mono.mono_set_assemblies_path.argtypes = [ctypes.c_char_p]
    mono.mono_set_assemblies_path.restype = None
    assembly_paths = [executable.parent, managed]
    if not without_harmony:
        assembly_paths.append(root / "Mods/0_TFP_Harmony")
    search = os.pathsep.join(map(str, assembly_paths))
    mono.mono_set_assemblies_path(os.fsencode(search))
    mono.mono_config_parse.argtypes = [ctypes.c_char_p]
    mono.mono_config_parse.restype = None
    mono.mono_config_parse(os.fsencode(mono_root / "etc/mono/config"))
    # Unity stores these beside its runtime instead of Mono's usual lib directory.
    mono.mono_dllmap_insert.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
    ]
    mono.mono_dllmap_insert.restype = None
    for name, filename in ((b"System.Native", "libmono-native.so"), (b"MonoPosixHelper", "libMonoPosixHelper.so")):
        mono.mono_dllmap_insert(None, name, None, os.fsencode(native / filename), None)

    mono.mono_jit_init_version.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    mono.mono_jit_init_version.restype = ctypes.c_void_p
    domain = mono.mono_jit_init_version(b"YukibotRuntimeChecks", b"v4.0.30319")
    if not domain:
        raise RuntimeError("Unity Mono could not create the test domain.")
    mono.mono_domain_assembly_open.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    mono.mono_domain_assembly_open.restype = ctypes.c_void_p
    assembly = mono.mono_domain_assembly_open(domain, os.fsencode(executable))
    if not assembly:
        raise RuntimeError("Unity Mono could not load the runtime checks.")
    mono.mono_jit_exec.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
    mono.mono_jit_exec.restype = ctypes.c_int
    native_values = [os.fsencode(executable), *(os.fsencode(argument) for argument in arguments)]
    if without_harmony:
        native_values.append(b"--defaults-without-harmony")
    native_arguments = (ctypes.c_char_p * len(native_values))(*native_values)
    return int(mono.mono_jit_exec(domain, assembly, len(native_values), native_arguments))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_directory", type=Path)
    parser.add_argument("--without-harmony", action="store_true", help="Check that defaults work without loading Harmony.")
    parser.add_argument("--executable", type=Path, help="Run another compiled 7D2D runtime harness.")
    parser.add_argument("--argument", action="append", default=[], help="Pass an argument to the runtime harness.")
    arguments = parser.parse_args()
    raise SystemExit(run(
        arguments.game_directory, without_harmony=arguments.without_harmony,
        executable=arguments.executable, arguments=tuple(arguments.argument),
    ))
