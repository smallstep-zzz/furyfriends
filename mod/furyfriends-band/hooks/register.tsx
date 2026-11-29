import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Row } from '../types'

const row = atom({ plugin: 'furyfriends-band', key: 'row' } as const, null)

const INTRO =
  'FuryFriends는 여러 명이 함께 쓰는 NPU 서버에서 컴파일·성능 측정 같은 무거운 작업을 순번제로 돌려, 서로 막히지 않고 공평하게 쓰도록 조율합니다.'
const SAFE = /^[\w.@-]+$/
const EVERY_MS = 10000

// fury snapshot 의 JSON 중 쓰는 부분만
type Snap = {
  free: boolean
  holder: { user: string; min: number } | null
  queue: unknown[]
  activity: { compile: boolean; serving: boolean }
  congestion: string
  me: string | null
  users: { user: string; priority_rank: number; credit_min: number }[]
}

const format = (s: Snap): string => {
  const dot = s.free ? '🟢' : s.holder ? '🔴' : '🟡'
  const state = s.free ? '바로 사용 가능' : s.holder ? `${s.holder.user} 독점 중 ${Math.round(s.holder.min)}분` : '순번 정리 중'
  const queue = s.queue.length ? ` · 대기 ${s.queue.length}명` : ''
  const act = (s.activity.compile ? ' · ⚙ 컴파일' : '') + (s.activity.serving ? ' · 🌐 서빙' : '')
  const me = s.users.find(u => u.user === s.me)
  const mine = me ? ` · 나 ${me.priority_rank}순위 credit ${me.credit_min > 0 ? '+' : ''}${me.credit_min}분` : ''
  return `${dot} FuryFriends ${state}${queue}${act} · 시간대 ${s.congestion}${mine}`
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)

    void (async () => {
      const home = (await $.process.run(['printenv', 'HOME'])).stdout.trim()

      const poll = async () => {
        let text: string
        try {
          const conf = JSON.parse(await $.fs.read(`${home}/.furyfriends.json`))
          if (!SAFE.test(conf.host) || !SAFE.test(conf.user)) throw new Error('~/.furyfriends.json 값이 올바르지 않습니다')
          const r = await $.process.run(
            [
              'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
              '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
              '-o', 'ControlMaster=auto', '-o', `ControlPath=${home}/.ssh/fury-%C`, '-o', 'ControlPersist=60',
              conf.host, `cd /root/${conf.user} && fury snapshot`,
            ],
            { timeoutMs: 20000 },
          )
          if (r.exitCode !== 0) throw new Error(r.stderr.trim().split('\n').pop() || `ssh 종료코드 ${r.exitCode}`)
          text = format(JSON.parse(r.stdout))
        } catch (err) {
          text = `🔌 FuryFriends 조회 실패: ${err instanceof Error ? err.message : String(err)} (python3 fury_setup.py 를 먼저 실행하세요)`
        }
        await update($, row, () => ({ text }))
      }

      await poll()
      $.clock.every(EVERY_MS, () => void poll())
    })()

    return started
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const current = await read($, row)

    if (e.props.hasSurvey || current === null) {
      return next(e)
    }

    const { Box, Button, Text } = $.ui.resolve(e)

    return (
      <Box>
        <Text>{current.text} </Text>
        <Button key="info" label="ⓘ info" onPress={() => $.ui.toast(INTRO)} />
      </Box>
    )
  })
}
