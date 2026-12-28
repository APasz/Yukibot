import ats from '../../../resources/app-icons/ats.jpg?url';
import beammp from '../../../resources/app-icons/beammp.png?url';
import ets from '../../../resources/app-icons/ets.jpg?url';
import factorio from '../../../resources/app-icons/factorio.jpg?url';
import gmod from '../../../resources/app-icons/gmod.jpg?url';
import minecraft from '../../../resources/app-icons/minecraft.png?url';
import satisfactory from '../../../resources/app-icons/satisfactory.jpg?url';
import sevendays from '../../../resources/app-icons/sevendays.jpg?url';
import undeadLegacy from '../../../resources/app-icons/undead_legacy.png?url';
import type { InstallProfile } from './installer';

const sources = { ats, beammp, ets, factorio, gmod, minecraft, satisfactory, sevendays };
export type AppIconScope = keyof typeof sources;
export const appIconScopes = Object.keys(sources) as readonly AppIconScope[];

export function appIconSource(scope: string, profile: InstallProfile = 'standard'): string | null {
  if (scope === 'sevendays' && profile === 'undead_legacy') return undeadLegacy;
  return Object.hasOwn(sources, scope) ? sources[scope as AppIconScope] : null;
}
