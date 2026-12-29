![The rover, and the page that drives it on a tablet and a phone: live video with distance lines and a ring round the pink ball it can chase, a map, and pads for driving and turning the camera](docs/splash.jpg)

# pi-top rover

Turn a pi-top [4] rover into a robot you drive from your phone or tablet. It runs in
the browser, so there is no app to install on your device.

## What it does

- **Drive with your thumbs**, or with the keyboard on a laptop. It stops when you let go.
- **See what it sees:** live video, a camera you can point around, and photos you can save.
- **Avoid bumps:** path lines and distance warnings on the video, and auto-stop before
  it drives into things.
- **Map where it has been**, and roughly where it saw obstacles.
- **Greet people by name:** it recognises the faces you add, on the robot itself. The camera
  can turn to follow them too.
- **Let it drive itself to a ball:** choose the pink, blue or green one and press **Go**. It
  stops just in front, and goes after the ball if it rolls away.
- **Talk through it:** what you type is spoken aloud and shown on its screen.
- **Give it some character:** eyes that blink, look around and smile.
- **Try it without a robot**, using the built-in practice mode. It drives round a room with furniture in it.

## Quick start

On the robot's Pi:

```
git clone https://github.com/EMRahman/pi-top-rover.git
cd pi-top-rover
sudo apt install espeak-ng     # once, to give the robot a voice
python3 -m rover
```

Open the address it prints on a phone or tablet on the same Wi-Fi, and type the PIN
it prints. To see the PIN again, press **Show it on the robot** and read the robot's
little screen, or run `python3 -m rover.pin` in the same folder. For face
recognition and starting with the Pi, see the [guide](docs/GUIDE.md).

No robot? Run `python3 -m rover --dry-run` on your computer.

## Or ask an AI agent to set it up

Copy this into a coding agent that can run commands on your computer, such as
Claude Code, on the same Wi-Fi as the robot:

```text
Help me set up and use the pi-top rover: https://github.com/EMRahman/pi-top-rover

First read README.md, docs/GUIDE.md and AGENTS.md in that repository. Then take me
through it one step at a time, in plain words, checking each step worked.

1. Ask whether I have the robot. If I don't, run the practice robot on this computer
   (python3 -m rover --dry-run) and show me around the page.
2. If I do, connect to it with SSH (usually pi@pi-top.local). If it needs a password,
   don't ask me to paste it here: tell me how to set up an SSH key myself.
3. Get the program into ~/pi-top-rover on the Pi and install the voice. If that
   folder already exists, tell me what is in it before changing anything, and never
   delete or overwrite its data folder.
4. Ask whether it should start whenever the Pi starts. If not, give me the command
   to run it myself.
5. Offer to set up face recognition.
6. Help me open the page on my phone, then try driving, the camera, auto-stop, photos,
   talking and faces.

Keep to these rules:
- Ask before installing, starting or stopping anything on the robot.
- Before the motors first run, have me lift the wheels off the floor. Don't drive the
  robot yourself unless I ask.
- Never open, copy or show anything in the data folder. It holds faces and the PIN.
  When I need the PIN, tell me to press "Show it on the robot" on the page and read
  the robot's screen, or to run python3 -m rover.pin myself, in the robot's folder.
  Don't run it for me, and don't repeat the PIN if you see it in an old log.
- Don't make the robot reachable from the internet.
- Don't change the code unless I ask.
```

## Before you drive

- **It cannot see stairs going down.** Auto-stop only knows about things ahead of it. Stay close
  when it drives itself.
- **Use it only on a home Wi-Fi you trust.** A PIN protects it, but nothing is encrypted.
  See [Security](docs/GUIDE.md#security).

## More

- [Guide](docs/GUIDE.md): every control, setup, adjusting, fixing problems and security.
- [Working on the code](AGENTS.md): for people and AI agents changing the program.

## Licence

[MIT](LICENSE). The face models are downloaded separately and have their own licences.
