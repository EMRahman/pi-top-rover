# pi-top rover guide

Everything about setting up, using and adjusting the robot. For the short version,
see the [front page](../README.md).

## Drive it from a tablet

On the Pi:

```
git clone https://github.com/EMRahman/pi-top-rover.git
cd pi-top-rover
sudo apt install espeak-ng     # once, to give the robot a voice
python3 -m rover
```

Open the address it prints on any phone or tablet on the same Wi-Fi, and type the
PIN it prints. Each device only has to do that once. To see the PIN again, see
[The PIN](#the-pin). In Safari,
Share > Add to Home Screen makes it full screen (if you already saved a bookmark
or home screen icon, add it again to see the new robot icon). Ctrl+C on the Pi stops it.

### The PIN

A phone or tablet that the robot doesn't know asks for the PIN. To see it:

- **Beside the robot:** press **Show it on the robot**, then look at the little screen on the
  robot. The PIN stays there for a minute. It works while the robot is asleep, and doesn't
  wake it. Press again if you need longer.
- **Or on the Pi**, in the robot's folder, run `python3 -m rover.pin`. Use this if the page
  says the screen isn't working, or nothing shows. The practice robot has no screen, so
  use this for it too.

The button only puts the PIN on the robot's screen. The robot doesn't say it aloud or send it
to the phone.

### Controls

| To do this | Touch | Keyboard |
| --- | --- | --- |
| Drive | Driving pad (a wheel in the middle): tap or hold an arrow, or slide any way | W A S D, or E for forward |
| Choose how fast it drives | **Slow**, **Mid** or **Fast**, in the **Speed** box under **Driving**. The slope fills up as you choose a faster one. It starts on **Slow** | Tab to the box, then the arrow keys |
| See how fast you're going | The number by **Driving** shows your speed. Tap it to swap between kph and mph. **Back** means you're going backwards | |
| Stop at once | Let go | Space or Escape, or let go |
| Turn the camera | Camera pad (a camera in the middle), or swipe on the picture | Arrow keys |
| See the camera's angle | Scales on the picture: sideways along the bottom, up and down at the edge next to the **Camera** section. The ends show how far it can go | |
| Camera straight ahead | Tap the middle of the Camera pad | C |
| Put driving on the other side | **Swap sides**, at the top of the **Camera** section | |
| See the keys, or make the arrow keys drive | | **Keys**, above the picture |
| Refuse to drive into things | **Auto-stop**, on by default | |
| Show or hide the path lines | **Lines** | |
| See who's there | **Who's there?** looks once, greets anyone it knows, and shows how sure it is. Faces have an outline for a couple of seconds | |
| Greet people by itself | **Auto greet** looks every second, and outlines the faces it sees | |
| Keep someone in view | **Follow face** turns the camera to follow someone it knows. That person's outline has thick blue corners | |
| Add or remove people | **Faces** | |
| Let it drive itself to a ball | **Self-driving**: choose **Pink**, **Blue** or **Green**, then **Go**. See [Self-driving](#self-driving) | |
| Stop it driving itself | The big **Stop** button, or touch the driving pad | Space, Escape or any driving key |
| Talk | Type at the top. It is spoken and shown on the robot's screen | |
| Put the robot to sleep | **Sleep** at the top (a moon on a phone). **Wake up** wakes it | |
| Turn the robot off | Tap the battery, then **Turn off**. The power button on the pi-top starts it again | |
| Take a photo | The camera button on the picture. Then press and hold the photo, or press **Save** | |

**Driving** is on the right and **Camera** on the left. If you would rather have them the
other way round, press **Swap sides**. Each phone, tablet or computer remembers its own
choice. The keys stay the same. If the robot is moving when you swap, it stops: let go,
then press again.

The robot has eyes on its little screen while someone is using it. They blink, look
where the camera looks, smile when it greets someone and open wide when **Auto-stop**
holds it back. Afterwards pi-top's own menu comes back. They also fall asleep and wake
up with the robot.

The robot's battery level is at the top left. It turns yellow at 20% and red at 10%. To
save it, the
camera is only on while a page is open and showing, while **Auto greet** or
**Follow face** is on, or while **Self-driving** has a ball chosen. It goes off after 30 seconds without any of these, and takes a
moment to wake up again.

The motors stop when you let go. They also stop within about a second if the
tablet loses its connection. When it comes back, let go and press again to drive on.

The keys in the table are how it starts. If you would rather drive with the arrow keys,
press **Keys** and choose **Arrows drive, letters turn the camera**. Then the arrow keys
drive, and the letters turn the camera: W or E for up, S for down, A for left and D for right.
C, Space and Escape do the same as before. Each computer remembers its own choice.
**Keys** also shows what every key does. The keys don't move the robot while that page is
open, and if it is moving when you press **Keys**, it stops: let go, then press again. A phone
or tablet with only a touchscreen doesn't show the **Keys** button.

W and E do the same thing, so use whichever you like. If you hold both, the robot carries on
until you let go of both.

After you click **Slow**, **Mid** or **Fast**, the arrow keys go on driving, or turning the
camera. If you got to them with the Tab key instead, the arrow keys change the speed.

On a keyboard, the robot also stops if you click in a text box or on a slider, or press
Ctrl, Alt or Cmd, while holding a key. Let go and press again to drive on. If your
keyboard doesn't have the letters W, E, A, S and D, use the keys in the same places.

The map is worked out from how far the wheels have turned. They can slip, so the robot
uses its gyroscope to feel how far it really turned, once it has learned which way round
the gyroscope is: see [below](#if-a-wheel-isnt-keeping-up). Before that, or without a
gyroscope, the map goes by the wheels alone and drifts more. It always drifts a little, so
now and then leave the robot still for 10 seconds, which helps the gyroscope too. Then put
it back where it began and press Restart to start again.

The map also shows what the distance sensor sees. The coloured block is what is ahead
now: green, yellow, then red. Orange squares are things it saw earlier, within 1.5 m.
They are rubbed out if it later sees straight through that spot. They are estimates: the
sensor can't tell how wide something is, and they drift with the map.

### If a wheel isn't keeping up

The robot checks its wheels while you drive. If one does much less than the other, the
page says which one. Stop, then turn the robot off and look at that wheel:

- Is the bolt that holds the wheel on tight? Are the motor's own bolts tight?
- Is anything wound round it or stuck in it?
- Is the motor's cable pushed all the way in?

The robot checks in two ways. Counters in the motors show when a motor turns too slowly.
They can't see a wheel slipping on its motor, so for that the robot uses the gyroscope in
the expansion plate, which feels it veer to one side when it should be going straight.

- The first time, leave the robot still for a few seconds, then turn on the spot for about 3 seconds.
  Push at least half way. That teaches the robot which way round its gyroscope is. Until then it can't notice a slipping wheel,
  and the map can't use the gyroscope.
- It remembers that, so after later starts it only needs to stand still for a few seconds before you drive.
- If you fix the pi-top on another way round, turn on the spot for 3 seconds again. Until you do, it may
  name the wrong wheel, and the map may turn the wrong way.
- To see if it is ready, press **Adjust** and look at **Loose-wheel check**.
- Then it needs about 10 seconds of driving straight, forwards or backwards. Short taps don't count.
- The message goes away by itself after about 10 seconds of driving well.
- Pushing against a wall or a chair leg, or a very slippery floor, can look the same as a loose bolt.
- It notices when a wheel does about a third less than the other, or worse. If it complains about good
  wheels, make `WHEEL_GAP` bigger at the top of `rover/wheels.py`. If it misses a bad one, make it smaller.
- Some expansion plates have no gyroscope. The program then prints
  `Not working: gyroscope` when it starts, **Adjust** says so too, and only the counters are used,
  for the map as well.

### Sleep

Press **Sleep** when you stop playing for a while. The wheels stop, then the camera and the
eyes go off, and the robot stops listening to its distance sensor. If it is talking, it goes
quiet. The page goes dark and shows a big **Wake up** button.

- **It also falls asleep by itself** when nobody has used it for 2 minutes, whether or not
  a page is open. The page warns you 10 seconds before: touch it to stay awake. Driving,
  typing, or holding a finger or key down all count as using it. To change the time, edit
  `SLEEP_AFTER` at the top of `rover/robot.py`. It is in seconds.
- **Auto greet** and **Follow face** keep it awake, because they are meant to work with
  nobody touching the page. You can still press **Sleep**. They stop looking while it
  sleeps, and carry on when it wakes.
- **Self-driving** doesn't keep it awake while it waits for a ball. Driving to one does. Falling
  asleep ends it, and it doesn't carry on when the robot wakes: press **Go** again.
- **Only Wake up wakes it.** Opening the page doesn't. While it is asleep it won't drive,
  turn the camera, talk or look for faces.
- Waking takes a second or so. The wheels wait until the distance sensor has started
  again. If the sensor doesn't start, the wheels work after 3 seconds and the page tells you.
  **Auto-stop** shows **can't see** until the sensor has picked something up again.
- The map, your settings and the way the camera points stay as they were.
- **Sleeping only saves some power.** The Pi itself stays on, so that you can wake the robot
  from the page, and it uses the most. Only **Turn off** saves that. You can also turn the
  robot off, or see its battery, while it is asleep.

## Start when the Pi starts

This is optional. It expects the project in `~/pi-top-rover`. On the Pi, stop the
program if it is running, then:

```
sudo loginctl enable-linger $USER
systemctl --user enable --now ~/pi-top-rover/systemd/rover.service
```

Then open `http://pi-top.local:8080` (or the Pi's own name or address). The program
also starts again by itself if it crashes. To look after it:

| To do this | On the Pi |
| --- | --- |
| See if it is running | `systemctl --user status rover` |
| See the PIN | `cd ~/pi-top-rover && python3 -m rover.pin`, or press **Show it on the robot** on the PIN page |
| See its messages | `journalctl _SYSTEMD_USER_UNIT=rover.service` |
| Stop it until the next start | `systemctl --user stop rover` |
| Start it again | `systemctl --user start rover` |
| No longer start with the Pi | `systemctl --user disable --now rover` |

The robot's messages no longer show the PIN, but old ones may. Check before you share
them to get help: see [Security](#security).

The Pi itself uses most of the power, so turn it off when you have finished: tap the
battery on the page.

## Path lines and distance

The lines on the video show the floor the robot will cover, with marks at 25 cm,
50 cm and 1 m. They bend as you steer, and stay on the floor when you turn the
camera. To match them to your robot, press **Adjust** and set the lens height and
robot width from a ruler. Level is already measured: change it only if the camera
has been knocked or refitted. The settings are saved on the robot.

The camera gives a small nod after it moves down. That takes up the slack in the
tilt joint, so it always ends up at the same angle. If you tighten the joint, set
`TILT_DIP` to 0 at the top of `rover/robot.py`. While **Follow face** is moving the
camera it doesn't nod, so the lines can be a little off. It nods once afterwards.

The ultrasonic sensor adds a coloured wall and a distance when something is
ahead: green, then yellow under 50 cm, then red with a red frame under 25 cm. Plug
it into **D3**, or change `DISTANCE_PORT` at the top of `rover/robot.py`. Ports A1 and A3
need expansion plate firmware 22 or newer. **Adjust** shows the live reading,
and whether the robot is ready to notice a loose wheel.

**The sensor looks forward, so it cannot see stairs going down.** It can also miss
soft, thin or slanted things. Near stairs, go slowly and stay close enough to
catch it.

**Auto-stop** keeps the robot from driving forward when the sensor sees something
about 20 cm away. It can still turn and reverse. It brakes earlier at higher speeds.
It switches back on each time the program starts. It only knows what the sensor
sees, so it cannot stop at stairs, and does nothing if the sensor is unplugged.
Change the distance with `AUTO_STOP_AT` at the top of `rover/robot.py`.

The **Auto-stop** button shows **can't see** in yellow until the sensor has picked up
something since the program started or the robot woke up, or if the sensor is missing or has a problem. Put
a hand in front of the sensor to check it: once it sees something, the button turns
green and says **on**. You can still switch **Auto-stop** off and on at any time.

## Self-driving

The robot can drive with nobody steering. So far it can do one thing: chase a ball. It is
made for the pink, blue and green table tennis balls that came with it (40 mm across).

**Before you start:** use it on the floor, away from stairs, and stay close enough to catch
it. The sensor can't see stairs going down, and it can miss thin or soft things such as chair
legs and curtains. Keep pets and small children out of its way.

1. Put a ball on the floor in front of the robot, up to about 1.5 metres away.
2. Press **Self-driving** and choose **Pink**, **Blue** or **Green**. The wheels stay still. If the
   robot sees the ball, there is a white ring round it on the picture. If you drive by hand, the ring
   goes away until you let go.
3. Press **Go**. The robot turns to the ball, drives to it slowly, and stops just in front of it. That
   is about 20 to 25 cm away, as near as **Auto-stop** lets it. If the ball rolls away, it goes
   after it again.
4. Press the big **Stop** button when you have had enough.

If it can't see the ball, it stays still and says so. It may turn the camera to where it last saw
the ball, but it doesn't drive about looking for it. **It sets off again by itself when it
sees the ball**, so press **Stop** before you pick the robot up or walk off.

It always drives at the **Slow** speed, whatever you chose under **Speed**.

### What stops it

Any of these ends it. It doesn't start again until somebody presses **Go**:

- **Stop** on any phone, tablet or computer that has the page open. So does the driving pad, a
  driving key, Space or Escape.
- **Sleep**, or turning the robot off.
- Closing or hiding the page where **Go** was pressed, going to another window or panel, or
  losing the Wi-Fi. That page keeps telling the robot that it is still there. If the robot hears
  nothing for more than half a second, it stops.
- Switching **Auto-stop** off, or a problem with the distance sensor, the camera, the wheels or
  the part that looks for the ball. The page says which.
- Pushing against something for a few seconds without moving.

If something else is between the robot and the ball, it waits until that has gone.

**Go** works only with **Auto-stop** on and a distance sensor that works. If **Auto-stop** still
says **can't see**, the panel says so: put a hand in front of the sensor to check it first.

**Self-driving** and **Follow face** both turn the camera, so **Go** switches **Follow face** off.

### If it doesn't see the ball, or chases something else

It looks for the colour first. Then the thing must be round, on the floor, and as big as a ball
would be there. It must find it in three pictures in a row before it moves.

- **Two balls of the same colour that touch** look like one long thing, so it doesn't see
  either. Move them apart. Different colours can touch.
- **A ball at the edge of the picture**, or half hidden, doesn't count. Turn the camera to it with
  the Camera pad.
- **In a dark room** it sees less. The blue ball is the hardest, because it is so dark. Switch
  on a light.
- **It takes something else for a ball.** Something round, the same colour and as big as a ball can
  fool it. Move that away.
- **It never sees a ball that is right in front of it.** Press **Adjust** and check the lens height.
  The robot uses it to work out how big a ball should look.

If it still goes wrong, change the colours:

1. Point the camera at the ball it doesn't see, or at the thing that fools it. Take a photo with the
   camera button on the page, and save it.
2. Open the photo in any program with a colour picker that shows hue, saturation and brightness
   (HSB or HSV). Pick a few places on the ball: the middle, and the darker part near the floor. Leave out the white shine.
3. Open `rover/balls.py`. `COLOURS` is at the top. For each ball it has the range of `hue`, and the
   least `strength` (saturation) and `brightness`. Make them just wide enough for what you picked.
   If something else fools it, make them narrower.
4. Start the program again, and try it with the wheels off the floor first.

These are in the same file:

- `SPIN` and `STEER` are how fast it turns, on the spot and while driving. If the motors hum but the
  robot doesn't turn, make `SPIN` a little bigger. If it swings from side to side, make `STEER` smaller.
- `SIGHTINGS` is how many pictures in a row must show the ball before it moves. Make it bigger if
  the robot sets off for things that aren't there.

## Recognising faces

Run this once on the Pi. It downloads two files (39 MB) from OpenCV's collection:

```
python3 -m rover.get_face_models
```

Then press **Faces** on the page, choose one or more photos of a person, and type
what the robot should say. Clear photos facing the camera work best. A few taken
in different light help.

With **Auto greet** on, the robot greets someone when they appear, and again only
after they have been out of sight for a minute. It is off each time the program
starts. If it mixes people up, raise `SAME_PERSON` at the top of `rover/faces.py`; if
it misses people, lower it.

With **Follow face** on, the camera turns to keep someone in view. The wheels never
move by themselves.

- It is off each time the program starts, and works with **Auto greet** on or off.
- It follows only people you have added in **Faces**, never strangers. If it sees
  several of them, it picks the biggest face and stays with that person until they leave.
- When they have been out of sight for about a second and a half, the camera goes back
  to straight ahead and waits for someone it knows.
- You always come first. Turn the camera yourself and it waits 4 seconds before
  following again. It leaves the camera where you pointed it until it sees someone to follow.
- Switching it off puts the camera straight ahead, unless you were the last to turn it.
- It keeps the camera on, which uses the battery faster. Switch it off when you have finished.

While the robot looks for faces, the page draws a white outline round each one it finds,
even if it doesn't know them. Thick blue corners show whom the camera is following.

- There are outlines only with **Who's there?**, **Auto greet** and **Follow face**. With
  all three off, the robot isn't looking for faces.
- The **Lines** button doesn't change them, and they are never in photos you take.
- An outline goes away when the robot looks and can't find the face, or stops looking.
  **Follow face** stops looking for a moment when you turn the camera yourself.
- With **Auto greet** alone, the robot looks only once a second, so an outline can trail
  behind someone who is moving. With **Follow face** it keeps up better.

If outlines slide off faces while the camera turns, change `CAMERA_LATE` at the top of
`rover/robot.py`. Make it bigger if they run ahead of the picture, and smaller if they lag.

If the camera swings from side to side, make `FOLLOW_PART` smaller at the top of
`rover/robot.py`. If it is too slow to keep up, make it bigger.

Face prints, one small picture of each person and the greetings are kept in the
`data/faces` folder on the Pi. **Remove** takes someone off the robot's list.
The robot can be fooled by a photo of someone, so don't use it as a lock.

If `people.json` is damaged, the robot sets it aside and starts with an empty
list. **Faces** shows the new name. The file may still hold face prints, even
after you use **Remove**. To delete it, open `~/pi-top-rover/data/faces` on the Pi
and delete the file named on the page. Look for older files named
`people-*.json` there too. Keep `people.json` for the people the robot knows now.

## Try it without the robot

```
python3 -m rover --dry-run
python3 -m unittest
```

The practice robot is in a room, with a television, a bookcase, a sofa, a table and a plant. Its
distance sensor sees the walls and the furniture, so you can try **Auto-stop**. With that off, the robot
bumps into them and gets no further. It fits under the table, and through the door on
its left into the hall. **Restart** beside the map starts a new map, but leaves the robot where it is in the room.

Add someone in **Faces**, with any photo, and a small child walks about in the room. Now
and then they go out of the door for a while and come back, so you can try **Follow face**.

There are also three balls on the floor, for **Self-driving**. The pink one rolls
away now and then, so you can watch the robot go after it. It can't see a ball that is behind something.

The practice robot is told where the balls are, so it doesn't try out the part that finds them in
real pictures. To test that part on made-up pictures, with balls, walls, skin and wood in bright and
dim light:

```
uv run --no-project --python 3.11 --with pillow --with "numpy<2" --with opencv-python-headless==4.6.0.66 python -m tests.try_balls
```

Do that after you change the numbers in `rover/balls.py`. It takes about a minute.

To change the code and copy it to your own robot, see [AGENTS.md](../AGENTS.md).

## If something is wrong

- **Drives or turns the wrong way:** check the ports at the top of `rover/robot.py` (M3 left, M0 right).
- **Camera turns the wrong way, or not at all:** check the ports at the top of `rover/robot.py` (S0 pan, S3 tilt).
- **The camera should turn further, or less:** change `PAN_LIMIT` and `TILT_LIMIT` at the top of `rover/robot.py`. The motors allow up to 90, but make sure the mount and cable don't catch.
- **The page says a wheel isn't keeping up:** check it for a loose bolt. See [If a wheel isn't keeping up](#if-a-wheel-isnt-keeping-up).
- **You want a different PIN:** change `pin` in `data/pin.json` on the Pi (4 to 12 digits) and restart. Every device then has to type the new one.
- **The page is dark and says the robot is asleep:** press **Wake up**. See [Sleep](#sleep).
- **It doesn't see the ball, or chases something else:** see [Self-driving](#if-it-doesnt-see-the-ball-or-chases-something-else).
- **Something is not working:** the page names the part, and the Pi's terminal has the details.

## Security

This is made for a home Wi-Fi you trust. Only devices that know the PIN can drive
the robot, turn it off, watch the camera, or see and change the saved faces, and other websites
can't reach it through your browser. But nothing is encrypted, so someone skilled
on the same Wi-Fi could still listen in. So:

- Do not forward the port to the internet.
- Do not use it on public, school or shared Wi-Fi.
- Stop the program when you are not using it.
- Anyone beside the robot can read the PIN, by pressing **Show it on the robot**. Anyone on
  your Wi-Fi can press it too, without the PIN, but only someone who can see the robot's
  screen can read it. If somebody shouldn't have it any more, change it: see
  [If something is wrong](#if-something-is-wrong).
- Never commit the `data/` folder. It holds people's faces and the PIN.
- Don't share `data/pin.json`. It also holds the secret key that lets the robot remember
  devices. To see only the PIN, see [The PIN](#the-pin).
- Older versions wrote the PIN in the robot's messages at every start, so old logs may
  still show it. If you have shared one, change `pin` in `data/pin.json` and restart the
  program. The old PIN is then useless, and every device has to type the new one.

## What's in the project

| Folder | What's in it |
| --- | --- |
| `rover/` | The program: `server.py` (web server), `robot.py` (motors, camera, sensors), `faces.py` (recognising people), `face.py` (the robot's own eyes), `wheels.py` (noticing a bad wheel), `selfdrive.py` (driving with nobody steering, safely), `balls.py` (finding and chasing a ball), `pin.py`, `simulator.py` (the practice robot), `room.py` (the room it is in) and the page in `web/` |
| `examples/` | `robot_moves.py`, a small first program: type a command, the robot makes one short move |
| `systemd/` | Starts the program when the Pi starts, if you want that |
| `tests/` | Tests, which need no robot |
| `docs/` | The full guide, and the picture on the front page |
| `data/` | Made on the robot: saved faces, face models, settings and the PIN. Git ignores it |
