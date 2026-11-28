/**
 * OpenInfraMap-inspired MapLibre GL power infrastructure styling for our
 * self-hosted UK/GB PMTiles archive (`tools/tiles/build_power_tiles.py`).
 *
 * Voltage colour palette and style design adapted from Open Infrastructure Map
 * (https://openinframap.org/copyright, CC BY 4.0).
 *
 * MapLibre expression structure adapted from openinframap/openinframap
 * (https://github.com/openinframap/openinframap), licensed under BSD-3-Clause:
 *
 *   Copyright Open Infrastructure Map contributors
 *
 *   Redistribution and use in source and binary forms, with or without
 *   modification, are permitted provided that the following conditions are met:
 *   1. Redistributions of source code must retain the above copyright notice,
 *      this list of conditions and the following disclaimer.
 *   2. Redistributions in binary form must reproduce the above copyright
 *      notice, this list of conditions and the following disclaimer in the
 *      documentation and/or other materials provided with the distribution.
 *   3. Neither the name of the copyright holder nor the names of its
 *      contributors may be used to endorse or promote products derived from
 *      this software without specific prior written permission.
 *
 *   THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
 *   AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
 *   IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
 *   ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
 *   LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
 *   CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
 *   SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
 *   INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
 *   CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
 *   ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
 *   POSSIBILITY OF SUCH DAMAGE.
 */

import {
	addProtocol,
	type DataDrivenPropertyValueSpecification,
	type ExpressionSpecification,
	type FilterSpecification
} from 'maplibre-gl';
import { Protocol } from 'pmtiles';
import { CHROME, type Mode } from '#lib/palette.js';

/** Canonical BMRS interconnector station codes tagged on `power_line` features in `power.pmtiles`. */
export const INTERCONNECTOR_CODES: ReadonlySet<string> = new Set([
	'INTFR',
	'INTIFA2',
	'INTELEC',
	'INTNED',
	'INTNEM',
	'INTIRL',
	'INTEW',
	'INTGRNL',
	'INTNSL',
	'INTVKL'
]);

export const POWER_PMTILES_PATH = '/tiles/power.pmtiles';
export const POWER_PMTILES_URL = `pmtiles://${POWER_PMTILES_PATH}`;

export const OIM_ATTRIBUTION =
	'<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>, ' +
	'style <a href="https://openinframap.org/copyright">OpenInfraMap</a>';

let pmtilesRegistered = false;

/** Register MapLibre's ``pmtiles://`` protocol handler once per browser session. */
export function registerPmtilesProtocol(): void {
	if (pmtilesRegistered || typeof window === 'undefined') return;
	const protocol = new Protocol();
	addProtocol('pmtiles', protocol.tile);
	pmtilesRegistered = true;
}

// Present in CARTO Positron & Dark Matter glyph sets.
export const OIM_FONT = ['Noto Sans Regular'];

export interface VoltageTier {
	label: string;
	minKv: number | null;
	color: Record<Mode, string>;
}

/**
 * OpenInfraMap voltage tiers (kV). Dark-mode tweaks keep HVDC and unknown
 * lines legible against CARTO Dark Matter while preserving the OIM hue ramp.
 */
export const VOLTAGE_SCALE: [number | null, Record<Mode, string>][] = [
	[null, { light: '#7A7A85', dark: '#9A9AA8' }],
	[10, { light: '#6E97B8', dark: '#7CA8CC' }],
	[25, { light: '#55B555', dark: '#5EC45E' }],
	[52, { light: '#B59F10', dark: '#CFB722' }],
	[132, { light: '#B55D00', dark: '#DC7A14' }],
	[220, { light: '#C73030', dark: '#E24C4C' }],
	[310, { light: '#B54EB2', dark: '#CE69CB' }],
	[550, { light: '#00C1CF', dark: '#22D3EE' }]
];

export const SPECIAL_VOLTAGES = {
	hvdc: { light: '#4E01B5', dark: '#8B5CF6' },
	traction: { light: '#A8B596', dark: '#B4C2A2' }
} as const;

/** Key tiers for the compact map legend (tuned to GB transmission voltages). */
export const VOLTAGE_LEGEND: { label: string; color: Record<Mode, string> }[] = [
	{ label: '400 kV', color: { light: '#B54EB2', dark: '#CE69CB' } },
	{ label: '275 kV', color: { light: '#C73030', dark: '#E24C4C' } },
	{ label: '132 kV', color: { light: '#B55D00', dark: '#DC7A14' } },
	{ label: '33–66 kV', color: { light: '#55B555', dark: '#5EC45E' } },
	{ label: 'HVDC', color: SPECIAL_VOLTAGES.hvdc }
];

// --- Feature attribute helpers ------------------------------------------------

const num = (field: string): ExpressionSpecification => [
	'to-number',
	['coalesce', ['get', field], 0],
	0
];

const voltage = num('voltage');
const output = num('output');
const area = num('area');

const freqNum: ExpressionSpecification = ['to-number', ['get', 'frequency'], -1];

const hvdcP: ExpressionSpecification = [
	'all',
	['has', 'frequency'],
	['!=', ['get', 'frequency'], ''],
	['==', freqNum, 0]
];

const tractionFreqP: ExpressionSpecification = [
	'all',
	['has', 'frequency'],
	['!=', ['get', 'frequency'], ''],
	['!=', freqNum, 50],
	['!=', freqNum, 60],
	['!=', freqNum, 0]
];

export const undergroundP: ExpressionSpecification = [
	'any',
	['==', ['get', 'location'], 'underground'],
	['==', ['get', 'location'], 'underwater'],
	['==', ['get', 'tunnel'], true],
	['all', ['==', ['get', 'type'], 'cable'], ['==', ['coalesce', ['get', 'location'], ''], '']]
];

const constructionP: ExpressionSpecification = ['coalesce', ['get', 'construction'], false];
const disusedP: ExpressionSpecification = ['coalesce', ['get', 'disused'], false];

// --- Filters ------------------------------------------------------------------

/** Power line visibility scaled by zoom + voltage (mirrors OpenInfraMap). */
export const powerLineVisibleFilter: FilterSpecification = [
	'all',
	[
		'any',
		['>', voltage, 199],
		hvdcP,
		['all', ['>', voltage, 99], ['>=', ['zoom'], 4]],
		['all', ['>', voltage, 49], ['>=', ['zoom'], 5]],
		['all', ['>', voltage, 24], ['>=', ['zoom'], 6]],
		['all', ['>', voltage, 9], ['>=', ['zoom'], 9]],
		['>', ['zoom'], 10]
	],
	[
		'any',
		['all', ['!=', ['get', 'line'], 'busbar'], ['!=', ['get', 'line'], 'bay']],
		['>', ['zoom'], 12]
	]
];

export const overheadLineFilter = (extra?: ExpressionSpecification): FilterSpecification =>
	[
		'all',
		['!', undergroundP],
		powerLineVisibleFilter,
		['!', disusedP],
		...(extra ? [extra] : [])
	] as FilterSpecification;

export const undergroundLineFilter = (extra?: ExpressionSpecification): FilterSpecification =>
	[
		'all',
		undergroundP,
		powerLineVisibleFilter,
		['!', disusedP],
		...(extra ? [extra] : [])
	] as FilterSpecification;

export const substationVisibleFilter: FilterSpecification = [
	'all',
	[
		'any',
		['>', voltage, 200],
		['all', ['>', voltage, 100], ['>', ['zoom'], 7]],
		['all', ['>', voltage, 9], ['>', ['zoom'], 10]],
		['>', ['zoom'], 10.5]
	],
	['any', ['!=', ['get', 'substation'], 'transition'], ['>', ['zoom'], 12]]
];

const substationPointAreaFilter: ExpressionSpecification = [
	'any',
	['==', area, 0],
	['all', ['<', area, 100], ['<', ['zoom'], 16]],
	['all', ['<', area, 250], ['<', ['zoom'], 15]],
	['<', ['zoom'], 13]
];

export const substationPointFilter: FilterSpecification = [
	'all',
	substationVisibleFilter,
	substationPointAreaFilter
];

export const substationLabelFilter: FilterSpecification = [
	'all',
	[
		'any',
		['>', voltage, 399],
		['all', ['>', voltage, 200], ['>', ['zoom'], 8]],
		['all', ['>', voltage, 100], ['>', ['zoom'], 10]],
		['all', ['>', voltage, 50], ['>', ['zoom'], 12]],
		['>', ['zoom'], 13]
	],
	['!=', ['get', 'substation'], 'transition']
];

export const lineLabelLowZoomFilter: FilterSpecification = [
	'all',
	powerLineVisibleFilter,
	['!', disusedP],
	['any', ['>', voltage, 350], hvdcP]
];

export const lineLabelFilter: FilterSpecification = [
	'all',
	powerLineVisibleFilter,
	['!', disusedP],
	['!=', ['get', 'line'], 'busbar'],
	['!=', ['get', 'line'], 'bay']
];

export const plantLabelFilter: FilterSpecification = [
	'any',
	['>', output, 500],
	['all', ['>', output, 100], ['>', ['zoom'], 8]],
	['all', ['>', output, 10], ['>', ['zoom'], 10]],
	['>', ['zoom'], 11.5]
];

// --- Paint & layout expressions ----------------------------------------------

export function voltageColor(field: string, mode: Mode): DataDrivenPropertyValueSpecification<string> {
	const stepExpr: unknown[] = ['step', num(field)];
	for (const [minKv, palette] of VOLTAGE_SCALE) {
		if (minKv === null) {
			stepExpr.push(palette[mode]);
		} else {
			stepExpr.push(minKv - 0.01, palette[mode]);
		}
	}

	return [
		'case',
		hvdcP,
		SPECIAL_VOLTAGES.hvdc[mode],
		tractionFreqP,
		SPECIAL_VOLTAGES.traction[mode],
		stepExpr as ExpressionSpecification
	];
}

export const powerOpacity: ExpressionSpecification = [
	'interpolate',
	['linear'],
	['zoom'],
	4,
	['case', constructionP, 0.3, 0.65],
	8,
	['case', constructionP, 0.35, 0.95]
];

export const voltageLineWidth: ExpressionSpecification = [
	'interpolate',
	['exponential', 1.1],
	['zoom'],
	4,
	['interpolate', ['linear'], voltage, 0, 0.5, 132, 0.9, 275, 1.3, 400, 1.7],
	10,
	['interpolate', ['linear'], voltage, 0, 1.0, 132, 1.8, 275, 2.4, 400, 3.0],
	16,
	[
		'match',
		['coalesce', ['get', 'line'], ''],
		['bay'],
		1.5,
		['busbar'],
		2,
		['interpolate', ['linear'], voltage, 0, 1.5, 30, 2.8, 132, 4, 400, 5.5]
	]
];

export function voltageOffset(index: 1 | 2 | 3): DataDrivenPropertyValueSpecification<number> {
	const spacing = 10;
	const offset = (index - 1) * spacing;
	return [
		'interpolate',
		['linear'],
		['zoom'],
		9.999,
		0,
		10,
		[
			'case',
			['has', 'voltage_3'],
			(offset - spacing) * 0.3,
			['has', 'voltage_2'],
			(offset - spacing / 2) * 0.3,
			0
		],
		18,
		[
			'case',
			['has', 'voltage_3'],
			offset - spacing,
			['has', 'voltage_2'],
			offset - spacing / 2,
			0
		]
	] as DataDrivenPropertyValueSpecification<number>;
}

export const substationRadius: ExpressionSpecification = [
	'interpolate',
	['linear'],
	['zoom'],
	5,
	['interpolate', ['linear'], voltage, 0, 0, 200, 1.2, 400, 2.2],
	12,
	['interpolate', ['linear'], voltage, 10, 1.2, 132, 3, 400, 5],
	16,
	6
];

export function labelPaint(mode: Mode) {
	return {
		'text-color': mode === 'dark' ? 'hsl(220, 15%, 88%)' : 'hsl(220, 15%, 18%)',
		'text-halo-color': mode === 'dark' ? 'hsla(220, 18%, 10%, 0.85)' : 'hsla(0, 0%, 98%, 0.9)',
		'text-halo-width': 1.5,
		'text-halo-blur': 0.5
	};
}

const localName: ExpressionSpecification = ['coalesce', ['get', 'name:en'], ['get', 'name'], ''];

const freqSuffix: ExpressionSpecification = [
	'case',
	hvdcP,
	' DC',
	tractionFreqP,
	['concat', ' ', ['get', 'frequency'], ' Hz'],
	''
];

const voltageText: ExpressionSpecification = [
	'concat',
	['to-string', ['round', voltage]],
	' kV'
];

export const lineLabelText: ExpressionSpecification = [
	'case',
	['all', ['has', 'voltage'], ['!=', localName, '']],
	['concat', localName, ' (', voltageText, freqSuffix, ')'],
	['has', 'voltage'],
	['concat', voltageText, freqSuffix],
	localName
];

export const lineLabelLowZoomText: ExpressionSpecification = localName;

export const substationLabelText: ExpressionSpecification = [
	'step',
	['zoom'],
	localName,
	11,
	[
		'case',
		['all', ['!=', localName, ''], ['has', 'voltage']],
		['concat', localName, ' ', voltageText, freqSuffix],
		['has', 'voltage'],
		['concat', 'Substation ', voltageText, freqSuffix],
		localName
	]
];

export const plantLabelText: ExpressionSpecification = [
	'case',
	['all', ['!=', localName, ''], ['>', output, 1]],
	['concat', localName, '\n', ['to-string', ['round', output]], ' MW'],
	localName
];

// --- Selectable interconnector BMU linear layers -----------------------------

/** Match `power_line` features tagged with one of the visible interconnector station codes. */
export function interconnectorFilter(codes: string[]): FilterSpecification {
	if (codes.length === 0) return ['==', ['literal', 1], 0];
	return ['in', ['get', 'interconnector'], ['literal', codes]];
}

function isSelectedIc(selected: string[]): ExpressionSpecification {
	const matching = selected.filter((s) => INTERCONNECTOR_CODES.has(s));
	if (matching.length === 0) return ['literal', false];
	return ['in', ['get', 'interconnector'], ['literal', matching]];
}

function isHoveredIc(hovered: string | null): ExpressionSpecification {
	if (!hovered || !INTERCONNECTOR_CODES.has(hovered)) return ['literal', false];
	return ['==', ['get', 'interconnector'], hovered];
}

export function interconnectorLineWidth(
	selected: string[],
	hovered: string | null
): ExpressionSpecification {
	const sel = isSelectedIc(selected);
	const hov = isHoveredIc(hovered);
	return [
		'interpolate',
		['linear'],
		['zoom'],
		4,
		['case', sel, 4.0, hov, 3.4, 2.4],
		8,
		['case', sel, 5.4, hov, 4.8, 3.4],
		13,
		['case', sel, 6.8, hov, 6.0, 4.5]
	];
}

export function interconnectorCasingWidth(
	selected: string[],
	hovered: string | null
): ExpressionSpecification {
	const sel = isSelectedIc(selected);
	const hov = isHoveredIc(hovered);
	return [
		'interpolate',
		['linear'],
		['zoom'],
		4,
		['case', sel, 7.6, hov, 6.2, 4.4],
		8,
		['case', sel, 9.8, hov, 8.2, 5.8],
		13,
		['case', sel, 11.8, hov, 10.0, 7.2]
	];
}

export function interconnectorCasingColor(
	selected: string[],
	hovered: string | null,
	mode: Mode
): DataDrivenPropertyValueSpecification<string> {
	const sel = isSelectedIc(selected);
	const hov = isHoveredIc(hovered);
	return ['case', sel, CHROME[mode].ink, hov, CHROME[mode].ink, CHROME[mode].surface];
}

export function interconnectorCasingOpacity(
	selected: string[],
	hovered: string | null
): ExpressionSpecification {
	const sel = isSelectedIc(selected);
	const hov = isHoveredIc(hovered);
	return ['case', sel, 0.95, hov, 0.55, 0.9];
}

export const interconnectorHitWidth: ExpressionSpecification = [
	'interpolate',
	['linear'],
	['zoom'],
	4,
	14,
	12,
	18
];
