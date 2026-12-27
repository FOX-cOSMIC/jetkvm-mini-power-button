"""Shows a failed trial's log without the boring lines. usage: story.py <log> [lines]"""
import re, sys
last, out = None, []
for line in open(sys.argv[1], errors='replace'):
    chip, _, text = line.rstrip().partition(' ')
    text = text.partition(' ')[2]
    if re.search(r'boot|cpu_start|heap|app_init|efuse|esp_image|@HEAP|spi_flash|disc_mode|channel_map|NimBLE: *$|^$|load:|coexist|sleep_gpio|esp_eth|@LIGHT|ANSWER', text): continue
    text = text.replace('"lastPress":"","lastSetup":"",', '')
    if (chip, text) != last: out.append(line.rstrip()[:210])
    last = (chip, text)
print(open(sys.argv[1], errors='replace').readline().strip()[:400]); print('\n'.join(out[-int(sys.argv[2]) if len(sys.argv) > 2 else -40:]))
