<?php
/**
 * Plugin Name:       μChameleon Connect
 * Plugin URI:        https://github.com/relic-se/uChameleon_CircuitPython
 * Description:       Adds the Connect page of the μChameleon guitar pedal to a page of the website, as the shortcode [uchameleon_connect] or as a block. It finds a pedal on the wifi network of the visitor, and sets one up over USB.
 * Version:           @VERSION@
 * Requires at least: 5.8
 * Requires PHP:      7.2
 * Author:            Cooper Dalrymple
 * License:           GPL-3.0-only
 * License URI:       https://www.gnu.org/licenses/gpl-3.0.html
 * Text Domain:       uchameleon-connect
 *
 * SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple (@relic-se)
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * The markup, the style and the script of the page (connect.html, connect.css and connect.js) are made from
 * connect/index.html of the firmware repository by wordpress/build_plugin.py, so that there is one copy of them.
 */

defined( 'ABSPATH' ) || exit;

define( 'UCHAMELEON_CONNECT_VERSION', '@VERSION@' );

/**
 * Registers the style and the scripts. They are only printed on a page that uses the shortcode or the block.
 */
function uchameleon_connect_register() {
	$url = plugin_dir_url( __FILE__ );

	wp_register_style( 'uchameleon-connect', $url . 'connect.css', array(), UCHAMELEON_CONNECT_VERSION );
	wp_register_script( 'uchameleon-connect', $url . 'connect.js', array(), UCHAMELEON_CONNECT_VERSION, true );
	wp_register_script(
		'uchameleon-connect-block',
		$url . 'block.js',
		array( 'wp-blocks', 'wp-element', 'wp-block-editor', 'wp-server-side-render' ),
		UCHAMELEON_CONNECT_VERSION,
		true
	);

	register_block_type(
		'uchameleon/connect',
		array(
			'editor_script'   => 'uchameleon-connect-block',
			'style'           => 'uchameleon-connect',
			'render_callback' => 'uchameleon_connect_render',
		)
	);
}
add_action( 'init', 'uchameleon_connect_register' );

/**
 * The page. It has ids, so a second one on the same page is left out.
 *
 * @return string
 */
function uchameleon_connect_render() {
	static $rendered = false;

	if ( $rendered ) {
		return '';
	}
	$rendered = true;

	wp_enqueue_style( 'uchameleon-connect' );
	wp_enqueue_script( 'uchameleon-connect' );

	$html = file_get_contents( __DIR__ . '/connect.html' );
	return false === $html ? '' : $html;
}
add_shortcode( 'uchameleon_connect', 'uchameleon_connect_render' );
