import { describe, expect, it } from 'vitest';
import { validateStyleMin } from '@maplibre/maplibre-gl-style-spec';
import {
	INTERCONNECTOR_CODES,
	OIM_FONT,
	POWER_PMTILES_PATH,
	POWER_PMTILES_URL,
	VOLTAGE_LEGEND,
	VOLTAGE_SCALE,
	interconnectorCasingColor,
	interconnectorCasingOpacity,
	interconnectorCasingWidth,
	interconnectorFilter,
	interconnectorHitWidth,
	interconnectorLineWidth,
	labelPaint,
	lineLabelFilter,
	lineLabelLowZoomFilter,
	lineLabelLowZoomText,
	lineLabelText,
	overheadLineFilter,
	plantLabelFilter,
	plantLabelText,
	powerOpacity,
	substationLabelFilter,
	substationLabelText,
	substationPointFilter,
	substationRadius,
	substationVisibleFilter,
	undergroundLineFilter,
	voltageColor,
	voltageLineWidth,
	voltageOffset
} from './openinframap.js';

describe('openinframap style helpers', () => {
	it('builds strictly ascending voltage step stops for both modes', () => {
		for (const mode of ['light', 'dark'] as const) {
			const expr = voltageColor('voltage', mode) as unknown[];
			expect(expr[0]).toBe('case');
			const stepExpr = expr[expr.length - 1] as unknown[];
			expect(stepExpr[0]).toBe('step');
			const stops: number[] = [];
			for (let i = 3; i < stepExpr.length; i += 2) {
				stops.push(stepExpr[i] as number);
			}
			expect(stops.length).toBe(VOLTAGE_SCALE.length - 1);
			for (let i = 1; i < stops.length; i++) {
				expect(stops[i]).toBeGreaterThan(stops[i - 1]);
			}
		}
	});

	it('creates distinct overhead and underground filters', () => {
		const overhead = overheadLineFilter() as unknown[];
		const underground = undergroundLineFilter() as unknown[];
		expect(overhead[0]).toBe('all');
		expect(underground[0]).toBe('all');
		expect(overhead[1]).toEqual(['!', underground[1]]);
	});

	it('provides valid self-hosted PMTiles URL, legend, offsets, and label paints', () => {
		expect(POWER_PMTILES_URL).toBe(`pmtiles://${POWER_PMTILES_PATH}`);
		expect(POWER_PMTILES_PATH.endsWith('.pmtiles')).toBe(true);
		expect(VOLTAGE_LEGEND.length).toBeGreaterThanOrEqual(4);
		expect((voltageOffset(2) as unknown[])[0]).toBe('interpolate');
		expect(labelPaint('light')['text-color']).not.toBe(labelPaint('dark')['text-color']);
	});

	it('passes MapLibre style-spec validation for every OIM power layer in both modes', () => {
		for (const mode of ['light', 'dark'] as const) {
			const textPaint = labelPaint(mode);
			const style = {
				version: 8,
				glyphs: 'https://tiles.basemaps.cartocdn.com/fonts/{fontstack}/{range}.pbf',
				sources: {
					'oim-power': {
						type: 'vector',
						url: POWER_PMTILES_URL
					}
				},
				layers: [
					{
						id: 'oim-power-plant-fill',
						type: 'fill',
						source: 'oim-power',
						'source-layer': 'power_plant',
						minzoom: 5,
						paint: {
							'fill-color': 'hsl(30, 20%, 35%)',
							'fill-opacity': ['case', ['coalesce', ['get', 'construction'], false], 0.08, 0.22]
						}
					},
					{
						id: 'oim-power-substation-fill',
						type: 'fill',
						source: 'oim-power',
						'source-layer': 'power_substation',
						filter: substationVisibleFilter,
						minzoom: 12,
						paint: { 'fill-color': voltageColor('voltage', mode), 'fill-opacity': 0.3 }
					},
					{
						id: 'oim-power-line-underground-1',
						type: 'line',
						source: 'oim-power',
						'source-layer': 'power_line',
						filter: undergroundLineFilter(),
						paint: {
							'line-color': voltageColor('voltage', mode),
							'line-width': voltageLineWidth,
							'line-dasharray': [3, 2],
							'line-offset': voltageOffset(1),
							'line-opacity': powerOpacity
						}
					},
					{
						id: 'oim-power-line-1',
						type: 'line',
						source: 'oim-power',
						'source-layer': 'power_line',
						filter: overheadLineFilter(),
						paint: {
							'line-color': voltageColor('voltage', mode),
							'line-width': voltageLineWidth,
							'line-offset': voltageOffset(1),
							'line-opacity': powerOpacity
						}
					},
					{
						id: 'oim-power-line-2',
						type: 'line',
						source: 'oim-power',
						'source-layer': 'power_line',
						filter: overheadLineFilter(['has', 'voltage_2']),
						minzoom: 10,
						paint: {
							'line-color': voltageColor('voltage_2', mode),
							'line-width': voltageLineWidth,
							'line-offset': voltageOffset(2),
							'line-opacity': powerOpacity
						}
					},
					{
						id: 'oim-power-substation-point',
						type: 'circle',
						source: 'oim-power',
						'source-layer': 'power_substation_point',
						filter: substationPointFilter,
						minzoom: 5,
						paint: {
							'circle-radius': substationRadius,
							'circle-color': voltageColor('voltage', mode),
							'circle-opacity': powerOpacity
						}
					},
					{
						id: 'oim-power-line-label-low',
						type: 'symbol',
						source: 'oim-power',
						'source-layer': 'power_line',
						filter: lineLabelLowZoomFilter,
						minzoom: 5,
						maxzoom: 10,
						layout: {
							'text-field': lineLabelLowZoomText,
							'text-font': OIM_FONT,
							'symbol-placement': 'line'
						},
						paint: textPaint
					},
					{
						id: 'oim-power-line-label',
						type: 'symbol',
						source: 'oim-power',
						'source-layer': 'power_line',
						filter: lineLabelFilter,
						minzoom: 10,
						layout: {
							'text-field': lineLabelText,
							'text-font': OIM_FONT,
							'symbol-placement': 'line'
						},
						paint: textPaint
					},
					{
						id: 'oim-power-substation-label',
						type: 'symbol',
						source: 'oim-power',
						'source-layer': 'power_substation_point',
						filter: substationLabelFilter,
						minzoom: 9,
						layout: {
							'text-field': substationLabelText,
							'text-font': OIM_FONT
						},
						paint: textPaint
					},
					{
						id: 'oim-power-plant-label',
						type: 'symbol',
						source: 'oim-power',
						'source-layer': 'power_plant_point',
						filter: plantLabelFilter,
						minzoom: 9,
						layout: {
							'text-field': plantLabelText,
							'text-font': OIM_FONT
						},
						paint: textPaint
					}
				]
			};

			const errors = validateStyleMin(style as never);
			expect(errors).toEqual([]);
		}
	});

	it('passes MapLibre style-spec validation for linear interconnector layers across states', () => {
		expect(INTERCONNECTOR_CODES.size).toBe(10);
		const states: { visible: string[]; selected: string[]; hovered: string | null }[] = [
			{ visible: [], selected: [], hovered: null },
			{ visible: ['INTFR', 'INTVKL'], selected: [], hovered: null },
			{ visible: ['INTFR', 'INTVKL'], selected: ['INTVKL'], hovered: 'INTFR' },
			{ visible: [...INTERCONNECTOR_CODES], selected: ['SGRWO'], hovered: null }
		];

		for (const mode of ['light', 'dark'] as const) {
			for (const st of states) {
				const style = {
					version: 8,
					sources: {
						'oim-power': { type: 'vector', url: POWER_PMTILES_URL }
					},
					layers: [
						{
							id: 'interconnectors-casing',
							type: 'line',
							source: 'oim-power',
							'source-layer': 'power_line',
							filter: interconnectorFilter(st.visible),
							paint: {
								'line-color': interconnectorCasingColor(st.selected, st.hovered, mode),
								'line-width': interconnectorCasingWidth(st.selected, st.hovered),
								'line-opacity': interconnectorCasingOpacity(st.selected, st.hovered)
							}
						},
						{
							id: 'interconnectors-line',
							type: 'line',
							source: 'oim-power',
							'source-layer': 'power_line',
							filter: interconnectorFilter(st.visible),
							paint: {
								'line-color': '#e87ba4',
								'line-width': interconnectorLineWidth(st.selected, st.hovered),
								'line-opacity': 0.95
							}
						},
						{
							id: 'interconnectors-hit',
							type: 'line',
							source: 'oim-power',
							'source-layer': 'power_line',
							filter: interconnectorFilter(st.visible),
							paint: {
								'line-color': '#000000',
								'line-width': interconnectorHitWidth,
								'line-opacity': 0
							}
						}
					]
				};
				const errors = validateStyleMin(style as never);
				expect(errors).toEqual([]);
			}
		}
	});
});
