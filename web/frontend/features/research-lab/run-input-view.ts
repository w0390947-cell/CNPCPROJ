import type { RunInput } from './client';

export function recipeForRun(input?: RunInput) {
  return input?.research_version === 3 || input?.research_version === 4
    ? undefined : input?.case;
}

export function inputRevision(input: RunInput) {
  return input.research_version === 3 ? input.profile_sha256 : input.revision;
}
