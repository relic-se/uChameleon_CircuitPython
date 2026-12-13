/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple (@relic-se)
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * The block of the editor. It shows what the server makes of it, so that there is nothing to build.
 */
( function ( blocks, element, blockEditor, serverSideRender ) {
	var el = element.createElement;

	blocks.registerBlockType( 'uchameleon/connect', {
		apiVersion: 2,
		title: 'μChameleon Connect',
		description: 'Finds a μChameleon pedal on the network, and sets one up over USB.',
		category: 'widgets',
		icon: 'admin-network',
		supports: { html: false },
		edit: function () {
			return el(
				'div',
				blockEditor.useBlockProps(),
				el( serverSideRender, { block: 'uchameleon/connect' } )
			);
		},
		save: function () {
			return null;
		}
	} );
} )( window.wp.blocks, window.wp.element, window.wp.blockEditor, window.wp.serverSideRender );
