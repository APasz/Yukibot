import ats from '../../../resources/app-icons/ats.jpg?url';
import beammp from '../../../resources/app-icons/beammp.png?url';
import ets from '../../../resources/app-icons/ets.jpg?url';
import fabric from '../../../resources/app-icons/fabric.png?url';
import factorio from '../../../resources/app-icons/factorio.jpg?url';
import forge from '../../../resources/app-icons/forge.png?url';
import gmod from '../../../resources/app-icons/gmod.jpg?url';
import legacyFabric from '../../../resources/app-icons/legacy_fabric.png?url';
import minecraft from '../../../resources/app-icons/minecraft.png?url';
import neoforge from '../../../resources/app-icons/neoforge.png?url';
import quilt from '../../../resources/app-icons/quilt.png?url';
import satisfactory from '../../../resources/app-icons/satisfactory.jpg?url';
import sevendays from '../../../resources/app-icons/sevendays.jpg?url';
import undeadLegacy from '../../../resources/app-icons/undead_legacy.png?url';
import type { components } from '../generated/api';
import { minecraftLoaders } from '../generated/installer.json';
import type { InstallProfile } from './installer';

export type MinecraftLoader = components['schemas']['MinecraftLoader'];
const sources = { ats, beammp, ets, factorio, gmod, minecraft, satisfactory, sevendays };
const minecraftSoftware: Record<MinecraftLoader, string> = {
  vanilla: minecraft,
  fabric,
  forge,
  neoforge,
  quilt,
  legacy_fabric: legacyFabric,
};
export type AppIconScope = keyof typeof sources;
export const appIconScopes = Object.keys(sources) as readonly AppIconScope[];

export function minecraftSoftwareLabel(game: string, software: MinecraftLoader): string {
  return `${game} · ${minecraftLoaders[software]}`;
}

export function gameLabel(
  game: string,
  scope: string | null | undefined,
  loader?: MinecraftLoader | null,
): string {
  return scope === 'minecraft' && loader && loader !== 'vanilla'
    ? minecraftSoftwareLabel(game, loader)
    : game;
}

export function appIconSource(
  scope: string,
  profile: InstallProfile = 'standard',
  software?: MinecraftLoader | null,
): string | null {
  if (scope === 'minecraft' && software) return minecraftSoftware[software];
  if (scope === 'sevendays' && profile === 'undead_legacy') return undeadLegacy;
  return Object.hasOwn(sources, scope) ? sources[scope as AppIconScope] : null;
}
