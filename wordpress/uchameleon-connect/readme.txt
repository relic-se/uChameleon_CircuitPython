=== μChameleon Connect ===
Contributors: relic-se
Tags: guitar, pedal, circuitpython, chameleon
Requires at least: 5.8
Tested up to: 6.7
Requires PHP: 7.2
Stable tag: @VERSION@
License: GPL-3.0-only
License URI: https://www.gnu.org/licenses/gpl-3.0.html

Puts the Connect page of the μChameleon guitar pedal on a page of your website.

== Description ==

The μChameleon is a CircuitPython guitar pedal that has a web page of its own over wifi. This plugin adds the page that
helps a visitor get to it:

* **Look on my network** asks the addresses that homes use for the pedal, and lists the pedals that answer, each with an
  Open button. Chrome and Edge ask the visitor once if the page may look at the devices of their network. Nothing is sent
  to your website or to anyone else.
* **Set up with USB** (Chrome and Edge on a computer) writes the wifi settings to the CIRCUITPY drive of the pedal and
  shows where to open it.
* A link to http://uchameleon.internal for a new pedal on its own network.

Use the shortcode `[uchameleon_connect]` in a page, or add the block "μChameleon Connect". The page can only be on a
page once.

The page takes the font of your theme and keeps its own colours (black cards, the pink and purple of the pedal), so it
looks best on a dark background.

The source is at https://github.com/relic-se/uChameleon_CircuitPython (connect/index.html).

== Installation ==

1. Upload the zip under Plugins, Add New Plugin, Upload Plugin, and activate it.
2. Add `[uchameleon_connect]` to a page, for example one called Connect.

Looking on the network needs Chrome or Edge, which ask the visitor once. Other browsers (Safari, Firefox and every browser
on an iPhone) show how to open the pedal by its name instead. Setting up over USB needs Chrome or Edge on a computer.

== Changelog ==

= 1.0 =
* First version.
