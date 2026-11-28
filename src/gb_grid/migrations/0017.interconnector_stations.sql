-- Group interconnector BMUs by physical interconnector instead of per-trader unit.
--
-- In BMRS, each interconnector has dozens of per-trader Demand/Generation BMUs
-- (IFD-*/IFG-* for IFA, I2D-*/I2G-* for IFA2, ILD-*/ILG-* for ElecLink,
-- IBD-*/IBG-* for BritNed, IND-*/ING-* for Nemo Link, IMD-*/IMG-* for Moyle,
-- IID-*/IIG-* for East-West, IGD-*/IGG-* for Greenlink, ISD-*/ISG-* for North
-- Sea Link, IVD-*/IVG-* for Viking Link) plus Error Administrator (EAD-/EAG-)
-- and Interconnector Error (IED-/IEG-) units.
--
-- Migration 0005 stripped only the trailing unit number, producing ~1,350
-- single-trader "stations" with inconsistent bmrs_fuel_type values (OTHER,
-- NULL, stale INTBN, etc.). This migration maps all 10 GB interconnectors to
-- their canonical BMRS codes (matching fuelinst.fuel_type) and normalises their
-- bmrs_fuel_type so dispatch, annual, output and map views treat each
-- interconnector as one selectable station.

ALTER TABLE bmu DROP COLUMN IF EXISTS station;

ALTER TABLE bmu
    ADD COLUMN station TEXT
        GENERATED ALWAYS AS (
            CASE
                WHEN bm_unit IS NULL OR bm_unit LIKE 'I_%' THEN
                    CASE
                        WHEN ngc_bm_unit ~ '^(IF[DG][-_]|(EA|IE)[DG]-FRAN)' THEN 'INTFR'
                        WHEN ngc_bm_unit ~ '^(I2[DG][-_]|(EA|IE)[DG]-IFA2)' THEN 'INTIFA2'
                        WHEN ngc_bm_unit ~ '^(IL[DG][-_]|(EA|IE)[DG]-ELEC)' THEN 'INTELEC'
                        WHEN ngc_bm_unit ~ '^(IB[DG][-_]|(EA|IE)[DG]-BRTN)' THEN 'INTNED'
                        WHEN ngc_bm_unit ~ '^(IN[DG][-_]|(EA|IE)[DG]-NEMO)' THEN 'INTNEM'
                        WHEN ngc_bm_unit ~ '^(IM[DG][-_]|(EA|IE)[DG]-MOYL)' THEN 'INTIRL'
                        WHEN ngc_bm_unit ~ '^(II[DG][-_]|(EA|IE)[DG]-EWIC)' THEN 'INTEW'
                        WHEN ngc_bm_unit ~ '^(IG[DG][-_]|(EA|IE)[DG]-GRN)'  THEN 'INTGRNL'
                        WHEN ngc_bm_unit ~ '^(IS[DG][-_]|(EA|IE)[DG]-NSL)'  THEN 'INTNSL'
                        WHEN ngc_bm_unit ~ '^(IV[DG][-_]|(EA|IE)[DG]-VKL)'  THEN 'INTVKL'
                        ELSE regexp_replace(ngc_bm_unit, '-?\d+[A-Z]?$', '')
                    END
                ELSE regexp_replace(ngc_bm_unit, '-?\d+[A-Z]?$', '')
            END
        ) STORED;

CREATE INDEX IF NOT EXISTS bmu_station_idx ON bmu (station);

UPDATE bmu
SET bmrs_fuel_type   = station,
    fuel_type_source = 'interconnector'
WHERE station IN (
    'INTFR', 'INTIFA2', 'INTELEC', 'INTNED', 'INTNEM',
    'INTIRL', 'INTEW', 'INTGRNL', 'INTNSL', 'INTVKL'
)
  AND bmrs_fuel_type IS DISTINCT FROM station;
