-- Calendar-derived aliases; ordering by feast date, multiple names per day.
CREATE TABLE IF NOT EXISTS whale.alias_catalog(ordinal integer PRIMARY KEY, alias text UNIQUE NOT NULL);
INSERT INTO whale.alias_catalog(ordinal,alias) VALUES
(1,'María'),
(2,'Basilio'),
(3,'Gregorio Nacianceno'),
(4,'Genoveva'),
(5,'Estefanía'),
(6,'Ángela de Foligno'),
(7,'Rigoberto'),
(8,'Simeón'),
(9,'Juan Neumann'),
(10,'Rafaela'),
(11,'Raimundo'),
(12,'Gúdula'),
(13,'Lucrecia'),
(14,'Eulogio'),
(15,'Dolores'),
(16,'Tomás de Cori'),
(17,'Benito Biscop'),
(18,'Hilario'),
(19,'Félix de Nola'),
(20,'Mauro'),
(21,'Raquel'),
(22,'Marcelo'),
(23,'Antonio Abad'),
(24,'Prisca'),
(25,'Marcelo Spínola'),
(26,'Sebastián'),
(27,'Fabián'),
(28,'Inés'),
(29,'Fructuoso'),
(30,'Laura'),
(31,'Vicente'),
(32,'Ildefonso'),
(33,'Francisco de Sales'),
(34,'Pablo'),
(35,'Timoteo'),
(36,'Tito'),
(37,'Ángela de Mérici'),
(38,'Enrique de Ossó'),
(39,'Tomás de Aquino'),
(40,'Pedro Nolasco'),
(41,'Martina'),
(42,'Juan Bosco'),
(43,'Marcela'),
(44,'Brígida'),
(45,'Candelaria'),
(46,'Blas'),
(47,'Óscar'),
(48,'Juana de Valois'),
(49,'Gilberto'),
(50,'Felipe de Jesús'),
(51,'Águeda'),
(52,'Pablo Miki'),
(53,'Dorotea'),
(54,'Ricardo'),
(55,'Jerónimo Emiliani'),
(56,'Apolonia'),
(57,'Escolástica'),
(58,'Pedro Maldonado'),
(59,'Eulalia'),
(60,'Benigno'),
(61,'Valentín'),
(62,'Cirilo'),
(63,'Metodio'),
(64,'Onésimo'),
(65,'Juliana'),
(66,'Teodoro'),
(67,'Eladio'),
(68,'Álvaro'),
(69,'Jacinta'),
(70,'Pedro Damián'),
(71,'Maximiano'),
(72,'Pascasio'),
(73,'Policarpo'),
(74,'Sergio'),
(75,'Modesto'),
(76,'Valerio'),
(77,'Alejandro'),
(78,'Porfirio'),
(79,'Gabriel'),
(80,'Leandro'),
(81,'David'),
(82,'Simplicio'),
(83,'Emeterio'),
(84,'Casimiro'),
(85,'Adriano'),
(86,'Olegario'),
(87,'Julián'),
(88,'Felicidad'),
(89,'Perpetua'),
(90,'Juan de Dios'),
(91,'Catalina de Bolonia'),
(92,'María Eugenia'),
(93,'Áurea'),
(94,'Maximiliano'),
(95,'Inocencio'),
(96,'Cristina'),
(97,'Matilde'),
(98,'Raimundo de Fitero'),
(99,'Abraham'),
(100,'Patricio'),
(101,'José de Arimatea'),
(102,'Cirilo de Jerusalén'),
(103,'José'),
(104,'Martín'),
(105,'Nicolás'),
(106,'Bienvenido'),
(107,'José Oriol'),
(108,'Toribio'),
(109,'Catalina de Suecia'),
(110,'Dimas'),
(111,'Braulio'),
(112,'Ruperto'),
(113,'Sixto'),
(114,'Eustasio'),
(115,'Zósimo'),
(116,'Amós'),
(117,'Renato'),
(118,'Hugo'),
(119,'Francisco de Paula'),
(120,'Ricardo de Wyche'),
(121,'Benito Massarari'),
(122,'Vicente Ferrer'),
(123,'Gala'),
(124,'Juan Bautista de la Salle'),
(125,'Julia'),
(126,'Dionisio'),
(127,'Casilda'),
(128,'Ezequiel')
ON CONFLICT DO NOTHING;
-- Ranking publication is atomic; only TOP100 memberships may change.
CREATE OR REPLACE FUNCTION whale.publish_top100(p_rows jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,whale AS $$
DECLARE rid bigint; ts timestamptz; n integer; item record; chosen text; base text; cycle integer;
BEGIN
  IF jsonb_typeof(p_rows) IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'Expected array'; END IF;
  SELECT count(DISTINCT x->>'address') INTO n FROM jsonb_array_elements(p_rows) x;
  IF jsonb_array_length(p_rows)<>100 OR n<>100 OR EXISTS (
    SELECT 1 FROM jsonb_array_elements(p_rows) x WHERE coalesce(x->>'address','') !~ '^0x[0-9a-f]{40}$'
  ) THEN RAISE EXCEPTION 'Expected 100 unique normalized addresses'; END IF;
  PERFORM pg_advisory_xact_lock(426090);
  ts:=clock_timestamp();
  INSERT INTO whale.screening_runs(criteria,status) VALUES ('{"group":"copytraders","limit":100}'::jsonb,'completed') RETURNING id INTO rid;
  FOR item IN SELECT x->>'address' AS addr FROM jsonb_array_elements(p_rows) WITH ORDINALITY t(x,ord) ORDER BY ord LOOP
    IF EXISTS (SELECT 1 FROM whale.wallets WHERE address=item.addr AND alias IS NOT NULL AND alias NOT LIKE 'Trader-%') THEN CONTINUE; END IF;
    cycle:=1;
    LOOP
      SELECT c.alias, CASE WHEN cycle=1 THEN c.alias ELSE c.alias||' '||cycle::text END INTO base,chosen
      FROM whale.alias_catalog c
      WHERE NOT EXISTS (SELECT 1 FROM whale.wallets w WHERE lower(w.alias)=lower(CASE WHEN cycle=1 THEN c.alias ELSE c.alias||' '||cycle::text END))
      ORDER BY c.ordinal LIMIT 1;
      EXIT WHEN FOUND;
      cycle:=cycle+1;
    END LOOP;
    INSERT INTO whale.wallets(address,alias) VALUES(item.addr,chosen)
    ON CONFLICT(address) DO UPDATE SET alias=excluded.alias WHERE wallets.alias IS NULL OR wallets.alias LIKE 'Trader-%';
  END LOOP;
  INSERT INTO whale.screening_candidates(run_id,address,rank,metrics)
    SELECT rid,x->>'address',ord::integer,x FROM jsonb_array_elements(p_rows) WITH ORDINALITY t(x,ord);
  UPDATE whale.wallet_memberships SET valid_to=ts WHERE universe='TOP100' AND NOT protected AND valid_to IS NULL
    AND NOT EXISTS (SELECT 1 FROM whale.screening_candidates c WHERE c.run_id=rid AND c.address=wallet_memberships.address);
  INSERT INTO whale.wallet_memberships(address,universe,valid_from,protected)
    SELECT c.address,'TOP100',ts,false FROM whale.screening_candidates c WHERE c.run_id=rid
    AND NOT EXISTS (SELECT 1 FROM whale.wallet_memberships m WHERE m.address=c.address AND m.universe='TOP100' AND m.valid_to IS NULL);
  RETURN rid;
END $$;
REVOKE ALL ON FUNCTION whale.publish_top100(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION whale.publish_top100(jsonb) TO whale_importer;
INSERT INTO whale.schema_migrations(version) VALUES ('009_santoral_aliases') ON CONFLICT DO NOTHING;
