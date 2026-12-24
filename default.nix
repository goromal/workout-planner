{
  buildPythonPackage,
  setuptools,
  lib,
  click,
  pyyaml,
  easy-google-auth
}:
buildPythonPackage rec {
  pname = "workout-planner";
  version = "0.0.0";
  pyproject = true;
  build-system = [ setuptools ];
  src = lib.cleanSource ./.;
  propagatedBuildInputs = [
    pyyaml
    click
    easy-google-auth
  ];
  doCheck = false;
}
