# AudioSocket at 24 kHz

These are unmodified files from [Asterisk 22.10.0](https://github.com/asterisk/asterisk/tree/22.10.0),
under GPL-2.0. See the header of each file. Ubuntu 24.04 ships Asterisk 20.6,
whose AudioSocket modules only carry 8 kHz sound. The image builds these two
modules against Ubuntu's own headers and keeps every other signed binary.
Remove this folder once the base image ships Asterisk 20.17, 22.7 or later.
