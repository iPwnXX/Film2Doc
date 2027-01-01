async (o) => {
  // 在 Codex 对话的 functions.exec 里用，把一窗的拼图和原声直接交给对话。用法见 direct-audio.md
  // o: {ear, run, media, win, start, end, sheets, mode, most}，或 {ear, wav, start, end, obs}
  const mode = o.mode || 'both'
  if (!['both', 'sound', 'pictures'].includes(mode)) throw Error('mode 只能写 both、sound 或 pictures')
  const q = (x) => "'" + String(x).replace(/'/g, "'\\''") + "'"
  const most = o.most || (mode === 'pictures' ? 3 : 1)  // 只是起步的张数，不保证都能到：整窗声音带 2 张、3 张时都丢过 1 张。到没到，看回报
  const all = mode === 'sound' ? [] : o.sheets || [], left = all.slice(most)
  const args = ['run', 'wav', 'media', 'win', 'start', 'end'].filter((k) => o[k] !== undefined).map((k) => '--' + k + ' ' + q(o[k]))
  for (const s of all) args.push('--sheet ' + q(s))  // 整批都登记，没轮到的也算缺
  args.push('--mode ' + mode + ' --most ' + most)
  const py = async (op, more = '') => {
    const r = await tools.exec_command({cmd: 'python3 -B ' + q((o.ear || 'ear') + '/receive.py') + ' ' + op + ' ' + args.join(' ') + more, max_output_tokens: 1100000, yield_time_ms: 30000})
    if (r.exit_code !== 0) throw Error('这次没有送：' + (r.output || '命令没跑完').slice(0, 400))
    return r.output.trim()
  }
  const d = JSON.parse(await py('info'))
  let b = ''
  const sound = d.sound && !d.silent
  if (sound) {
    for (let i = 0; i < d.parts; i++) b += await py('part', ' --n ' + i)
    if (b.length !== d.base64_length || !b.startsWith('UklG') || !/^[A-Za-z0-9+/]+=*$/.test(b)) throw Error('声音没传完整，这次没有送。分段再试')
  }
  const pics = []
  for (const s of d.sheets) pics.push(await tools.view_image({path: s.file}))
  const names = d.sheets.map((s) => s.name)
  const send = o.run || o.obs ? Number(await py('note', (o.obs ? ' --obs ' + q(o.obs) : '') + (d.sound ? ' --sha256 ' + d.wav_sha256 : ''))) : null
  text({send, win: d.win, start_ms: d.start_ms, end_ms: d.end_ms, wav_bytes: sound ? d.wav_bytes : 0, wav_sha256: d.wav_sha256, sheets: names, left,
    then: (names.length ? `送了 ${names.length} 张图，每张前面有图名。对着图名逐张看到了才算，少了的单独补送。` : '') + (left.length ? `还有 ${left.length} 张没送，在 left 里。` : '')
      + (o.run ? `看完、听完就回报，没收到的不要写：python3 -m core.cli received --run ${q(o.run)} --win ${d.win} --send ${send}` + (names.length ? ' --got 看到的图名' : '') + (sound ? ' --heard（真的听到了才加）' : '') : ''),
    note: d.silent ? '这一段的声音样本全是零，没有送声音' : sound ? '声音在最后。真的听见了才算听过；没听见就照实写，不要拿转写顶替' : '这次只送了图'})
  for (let i = 0; i < pics.length; i++) { text('下面是 ' + names[i]); image(pics[i]) }
  if (sound) audio('data:audio/wav;base64,' + b)
}
