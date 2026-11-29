export type Row = { text: string }

declare module 'claude-code' {
  interface PluginState {
    'furyfriends-band': { row: Row | null }
  }
}
