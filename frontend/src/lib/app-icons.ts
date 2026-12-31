import ats from '../../../resources/app-icons/ats.jpg?url';
import beammp from '../../../resources/app-icons/beammp.png?url';
import ets from '../../../resources/app-icons/ets.jpg?url';
import fabric from '../../../resources/app-icons/fabric.png?url';
import factorio from '../../../resources/app-icons/factorio.jpg?url';
import forge from '../../../resources/app-icons/forge.png?url';
import gmod from '../../../resources/app-icons/gmod.jpg?url';
import minecraft from '../../../resources/app-icons/minecraft.png?url';
import neoforge from '../../../resources/app-icons/neoforge.png?url';
import satisfactory from '../../../resources/app-icons/satisfactory.jpg?url';
import sevendays from '../../../resources/app-icons/sevendays.jpg?url';
import undeadLegacy from '../../../resources/app-icons/undead_legacy.png?url';
import type { InstallProfile, ServerSoftware } from './installer';

const sources = { ats, beammp, ets, factorio, gmod, minecraft, satisfactory, sevendays };
const minecraftSoftware: Record<ServerSoftware, string> = {
  vanilla: minecraft,
  fabric,
  forge,
  neoforge,
};
export type AppIconScope = keyof typeof sources;
export const appIconScopes = Object.keys(sources) as readonly AppIconScope[];

export function appIconSource(
  scope: string,
  profile: InstallProfile = 'standard',
  software?: ServerSoftware,
): string | null {
  if (scope === 'minecraft' && software) return minecraftSoftware[software];
  if (scope === 'sevendays' && profile === 'undead_legacy') return undeadLegacy;
  return Object.hasOwn(sources, scope) ? sources[scope as AppIconScope] : null;
}
