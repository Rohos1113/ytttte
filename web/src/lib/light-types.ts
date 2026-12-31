/** DTO для нод «Свет и эффекты», «Локации со светом», «Кадры со светом». */

export interface LightProfileLocation {
  location_id: string;
  lighting: string;
  effects: string;
  prompt: string;
  revision: number;
  profile_sha: string;
  source_key: string;
  updated_at: string;
}

export interface LightProfilesResponse {
  updated_at: string | null;
  count: number;
  locations: LightProfileLocation[];
}

export type LitImageState = "ready" | "stale" | "missing" | "no_profile" | "no_location_light";

export interface LitImageVersion {
  image_path: string;
  image_sha256: string;
  preview_url: string;
  created_at?: string | null;
  profile_revision?: number | null;
  profile_sha?: string | null;
  prompt_chars?: number;
  active: boolean;
  selected: boolean;
  coherent: boolean;
}

export interface LitLocationItem {
  code: string;
  location_id: string;
  name: string;
  base_preview_url: string;
  base_sha256: string;
  preview_url: string | null;
  image_path?: string | null;
  image_sha256?: string | null;
  dimensions?: number[] | null;
  state: LitImageState;
  stale: boolean;
  prompt?: string;
  profile: {
    revision: number;
    profile_sha: string;
    lighting: string;
    effects: string;
  };
  error?: string | null;
  selected?: boolean;
  version_count?: number;
  versions?: LitImageVersion[];
}

export interface LitLocationGallery {
  items: LitLocationItem[];
  total: number;
  ready: number;
  stale: number;
  profiles_count?: number;
}

export interface LitFrameItem {
  shot_id: string;
  frame_number: number;
  location_id: string;
  name: string;
  base_preview_url: string;
  base_sha256: string;
  preview_url: string | null;
  image_path?: string | null;
  image_sha256?: string | null;
  dimensions?: number[] | null;
  state: LitImageState;
  stale: boolean;
  error?: string | null;
  profile: {
    revision: number;
    profile_sha: string;
  } | null;
  location_light_sha256: string;
  selected?: boolean;
  version_count?: number;
  versions?: LitImageVersion[];
}

export interface LitFrameGallery {
  items: LitFrameItem[];
  total: number;
  ready: number;
  stale: number;
}
