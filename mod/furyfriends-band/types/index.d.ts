export type Row = { text: string; chat?: string }

declare module 'claude-code' {
  interface PluginState {
    'furyfriends-band': { row: Row | null }
  }
}
