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
  machine?: { compile: { user: string; cpu_cores: number; mem_gib: number }[]; npu_users: string[]; npu_by_device?: Record<string, string[]>; mem_free_gib: number | null; cpu_pct: number | null; online: string[] }
  lanes?: { user: string; running: string | null; waiting: string[] }[]
  chat?: { t: number; user: string; text: string }[]
  users: { user: string; priority_rank: number; credit_min: number }[]
}

const format = (s: Snap, now: number): string => {
  const dot = s.free ? '🟢' : s.holder ? '🔴' : '🟡'
  const state = s.free ? '바로 사용 가능' : s.holder ? `${s.holder.user} 독점 중 ${Math.round(s.holder.min)}분` : '순번 정리 중'
  const queue = s.queue.length ? ` · 대기 ${s.queue.length}명` : ''
  const comp = s.machine?.compile ?? []
  const wait = (s.lanes ?? []).filter(l => l.waiting.length).map(l => `${l.user} 대기 ${l.waiting.length}개`).join(', ')
  // 컴파일러가 차지하는 메모리·CPU(코어 수)를 사용자별로. 못 읽으면 컴파일 중이라는 표시만
  const act = (comp.length ? ' · ⚙ 컴파일 ' + comp.slice(0, 2).map(c => `${c.user} ${Math.round(c.mem_gib)}G ${Math.round(c.cpu_cores)}코어`).join(', ') : s.activity.compile ? ' · ⚙ 컴파일' : '') + (wait ? ` (${wait})` : '') + (s.activity.serving ? ' · 🌐 서빙' : '')
  const m = s.machine
  const dev = m ? Object.entries(m.npu_by_device ?? {}).map(([d, u]) => `${d.replace('npu', 'NPU')} ${u.join(',')}`).join(' ') || (m.npu_users.length ? `NPU ${m.npu_users.join(',')}` : '') : ''
  const load = m ? (dev ? ` · ${dev}` : '') + ` · 접속 ${m.online.join(',') || '없음'} · 남은메모리 ${Math.round(m.mem_free_gib ?? 0)}G · CPU ${m.cpu_pct ?? '-'}%` : ''
  const c = s.chat?.at(-1)  // 1시간 안의 마지막 워키토키 메시지만
  const talk = c && now / 1000 - c.t < 3600 ? ` · 💬 ${c.user}: ${c.text.slice(0, 40)}` : ''
  return `${dot} FuryFriends ${state}${queue}${act}${load} · 시간대 ${s.congestion}${talk}`
}

// 워키토키 버튼이 보여 줄 최근 메시지 5개 (몇 분 전 보낸사람: 내용)
const chatText = (s: Snap, now: number): string =>
  (s.chat ?? []).slice(-5).map(c => `${Math.max(0, Math.round((now / 1000 - c.t) / 60))}분 전 ${c.user}: ${c.text}`).join('\n')

const INSTALL = 'AI에게 "https://github.com/smallstep-zzz/furyfriends 를 설치해서 써줘"라고 하세요'

// 사람이 할 일이 있으면 그 말로, 일시적인 문제면 자동 재시도 중이라고 알린다
const explain = (msg: string): string =>
  /HOST IDENTIFICATION|Host key verification/.test(msg) ? '서버 호스트 키가 바뀌었습니다. 서버 관리자에게 확인이 필요합니다'
  : /Permission denied/.test(msg) ? 'SSH 키 로그인이 되지 않습니다'
  : /timed out|refused|unreachable|resolve|banner|closed/i.test(msg) ? '서버에 연결할 수 없습니다 (네트워크/VPN/서버 상태). 자동으로 다시 시도합니다'
  : /No such file|can't open|not found/.test(msg) ? `서버에 FuryFriends가 없습니다. ${INSTALL}`
  : msg

// '를 안전하게 넣어 원격 셸이 메시지를 명령으로 해석하지 못하게 한다
const q = (s: string) => `'${s.replace(/'/g, `'\\''`)}'`

export const register: Register = on => {
  on('command.run', { command: 'say' }, async ($, e) => {
    const text = e.args.trim().replace(/\s+/g, ' ').slice(0, 200)
    if (!text) return { isTextDisplayOnly: true, text: '사용법: /say 한 줄 메시지 (같이 쓰는 사람들의 FuryFriends 화면에 뜹니다)' }
    try {
      const home = (await $.process.run(['printenv', 'HOME'])).stdout.trim()
      const conf: { host: string; user: string } = JSON.parse(await $.fs.read(`${home}/.furyfriends.json`))
      if (!SAFE.test(conf.host) || !SAFE.test(conf.user)) return { isTextDisplayOnly: true, text: '~/.furyfriends.json 값이 올바르지 않습니다' }
      const r = await $.process.run(
        ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', '-o', 'ControlMaster=auto', '-o', `ControlPath=${home}/.ssh/fury-%C`,
          '-o', 'ControlPersist=60', conf.host, `cd /root/${conf.user} && (fury say ${q(text)} || python3 /root/.furyfriends/fury.py say ${q(text)})`],
        { timeoutMs: 20000 },
      )
      return { isTextDisplayOnly: true, text: r.exitCode === 0 ? `전달했어요: ${text}` : `전달하지 못했어요: ${r.stderr.trim().split('\n').pop() ?? r.exitCode}` }
    } catch {
      return { isTextDisplayOnly: true, text: `아직 설정이 없습니다. ${INSTALL}` }
    }
  })

  let lastGood: { text: string; at: number } | null = null
  let lastChat = ''

  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'say', description: '같이 쓰는 사람들에게 한 줄 메시지 보내기 (FuryFriends)', argumentHint: '<한 줄 메시지>' })
    const started = await next(e)

    void (async () => {
      const home = (await $.process.run(['printenv', 'HOME'])).stdout.trim()

      const poll = async (): Promise<boolean> => {
        const now = await $.clock.now()
        let text: string
        let ok = false
        try {
          let conf: { host: string; user: string }
          try {
            conf = JSON.parse(await $.fs.read(`${home}/.furyfriends.json`))
          } catch {
            lastGood = null
            await update($, row, () => ({ text: `🔌 FuryFriends: 아직 설정이 없습니다. ${INSTALL}` }))
            return false
          }
          if (!SAFE.test(conf.host) || !SAFE.test(conf.user)) throw new Error('~/.furyfriends.json 값이 올바르지 않습니다')
          // 서버 재시작으로 fury 링크가 사라졌으면 스스로 복구하고, 안 되면 fury.py 를 직접 실행
          const remote =
            `f=/root/.furyfriends/fury.py; [ -e /usr/local/bin/fury ] || ln -sf $f /usr/local/bin/fury 2>/dev/null; ` +
            `cd /root/${conf.user} && (fury snapshot 2>/dev/null || python3 $f snapshot)`
          const r = await $.process.run(
            [
              'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
              '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
              '-o', 'ControlMaster=auto', '-o', `ControlPath=${home}/.ssh/fury-%C`, '-o', 'ControlPersist=60',
              conf.host, remote,
            ],
            { timeoutMs: 25000 },
          )
          if (r.exitCode !== 0) throw new Error(r.stderr.trim().split('\n').pop() || `ssh 종료코드 ${r.exitCode}`)
          const snap: Snap = JSON.parse(r.stdout)
          text = format(snap, now)
          lastChat = chatText(snap, now)
          lastGood = { text, at: now }
          ok = true
        } catch (err) {
          const why = explain(err instanceof Error ? err.message : String(err))
          // 일시적 장애에는 마지막 정상 상태를 흐리게 남겨 둔다 (10분까지)
          text = lastGood && now - lastGood.at < 600000
            ? `${lastGood.text} · ⚠ ${Math.round((now - lastGood.at) / 1000)}초 전 정보 (${why})`
            : `🔌 FuryFriends: ${why}`
        }
        await update($, row, () => ({ text, chat: lastChat }))
        return ok
      }

      // 겹치지 않게 한 번에 하나씩, 실패하면 간격을 늘려(최대 2분) 서버와 내 작업에 부담을 주지 않는다
      let fails = 0
      const loop = async () => {
        fails = (await poll()) ? 0 : fails + 1
        $.clock.after(fails === 0 ? EVERY_MS : Math.min(EVERY_MS * 2 ** fails, 120000), () => void loop())
      }
      await loop()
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
        <Button key="talk" label="💬 워키토키" onPress={() => { $.ui.toast(current.chat || '아직 메시지가 없습니다', { timeoutMs: 8000 }); void $.prompt.fill({ text: '/say ' }) }} />
        <Text> </Text>
        <Button key="info" label="ⓘ" onPress={() => $.ui.toast(INTRO)} />
      </Box>
    )
  })
}
